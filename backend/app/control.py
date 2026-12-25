"""v0.4 control plane (contract: docs/ARCHITECTURE.md, "Cloud API v0.4").

- Actuator registry: SV1-SV4, P1, P2. State = what the Pi last reported, never a wish.
- Command queue: the app queues, the Pi polls (GET) and ACKs (POST). The Pi decides whether to carry
  a command out; the cloud never switches anything.
- Telemetry batches from the Pi, deduplicated on (device_id, record id) so a re-sent batch is harmless.
- Watering thresholds: config the app edits and the Pi reads (GET /devices/{id}/config). Changing them never
  switches anything; the Pi decides when (and whether) to apply them.
- Water tank refill levels (where P2 starts / stops): one setting per Pi, same idea, same config route.

Imported by app.main at the end of the module (app.main is the entry point).
"""
import hashlib
import json
import time
from typing import Annotated, Literal, Union

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator

from app import main as core

router = APIRouter()

ACTUATORS = [
    # id, kind, controller, role, zone_id
    ('SV1', 'solenoid', 'mega', 'water tank outlet -> P1', None),
    ('SV2', 'solenoid', 'mega', 'fertigation tank outlet -> P1', None),
    ('SV3', 'solenoid', 'mega', 'Zone 1 valve', 1),
    ('SV4', 'solenoid', 'mega', 'Zone 2 valve', 2),
    ('P1', 'pump', 'mega', 'main pump', None),
    ('P2', 'pump', 'mega', 'well pump, refills the water tank (assumption)', None),
]
# Removed from the design (MV1: 2026-12-24). An existing database keeps the row, but the API no longer lists it or
# takes commands for it. Its old telemetry, and new records from a Pi still on older code, are accepted as history.
RETIRED_ACTUATORS = ('MV1',)
PENDING = ('queued', 'delivered')
RESULTS = ('done', 'rejected', 'failed')
MAX_RUN_S = 600               # matches the Pi's max_run_s (the Mega's own max-ON cap is 30 min)
MAX_REFILL_S = 300            # matches the Pi's P2 refill hard cap (the well has no level sensor)
EARLIEST_AT = 1735689600.0    # 2025-01-01: anything older is a Pi clock without NTP
MAX_FUTURE_S = 300
POLL_LIMIT = 20
MIN_THRESHOLD_GAP = 5         # percentage points between low and high, so the Pi does not start/stop on noise
REFILL_START, REFILL_STOP = 20.0, 80.0        # used until someone saves other levels (same as the Pi's own defaults)
REFILL_START_RANGE, REFILL_STOP_RANGE = (15, 50), (40, 95)    # same limits as the Pi (edge/edge/cloud.py) and the app
MIN_REFILL_GAP = 20


def init_tables(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS actuators(id TEXT PRIMARY KEY, kind TEXT NOT NULL, controller TEXT NOT NULL, role TEXT NOT NULL, zone_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, state TEXT, state_at REAL, state_received_at REAL);
    -- AUTOINCREMENT: command IDs are never reused, so the Pi can remember the IDs it has executed.
    CREATE TABLE IF NOT EXISTS commands(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, type TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL, requested_by TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, delivered_at REAL, delivery_count INTEGER NOT NULL DEFAULT 0, acked_at REAL, result_detail TEXT);
    CREATE INDEX IF NOT EXISTS idx_commands_pending ON commands(device_id,status,id);
    CREATE TABLE IF NOT EXISTS telemetry_records(device_id TEXT NOT NULL, record_id TEXT NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL, received_at REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(device_id,record_id));
    CREATE INDEX IF NOT EXISTS idx_telemetry_records_at ON telemetry_records(kind,at);
    CREATE TABLE IF NOT EXISTS refill_levels(device_id TEXT PRIMARY KEY, start_pct REAL NOT NULL, stop_pct REAL NOT NULL, updated_at REAL NOT NULL, updated_by TEXT NOT NULL);
    ''')
    db.executemany('INSERT OR IGNORE INTO actuators(id,kind,controller,role,zone_id) VALUES(?,?,?,?,?)', ACTUATORS)


def expire_commands(now):
    with core.conn() as db:
        db.execute("UPDATE commands SET status='expired' WHERE status IN ('queued','delivered') AND expires_at<=?", (now,))


# ----------------------------------------------------------------------------------- helpers

def actuator_row(r):
    return dict(r, enabled=bool(r['enabled']))


def command_row(r):
    return dict(r, args=json.loads(r['args']))


def require_pi(db, device_id):
    if not db.execute("SELECT 1 FROM devices WHERE id=? AND kind='raspberry-pi'", (device_id,)).fetchone():
        raise HTTPException(404, 'No registered raspberry-pi with this id')


def get_command(db, cid):
    r = db.execute('SELECT * FROM commands WHERE id=?', (cid,)).fetchone()
    if r is None:
        raise HTTPException(404, 'Command not found')
    return command_row(r)


# ---------------------------------------------------------------------------------- actuators

class ActuatorUpdate(core.Strict):
    enabled: bool


@router.get('/actuators', dependencies=[Depends(core.app_auth)], tags=['actuators'])
def actuators():
    with core.conn() as db:
        return [actuator_row(r) for r in db.execute('SELECT * FROM actuators ORDER BY rowid')
                if r['id'] not in RETIRED_ACTUATORS]


@router.get('/actuators/{aid}', dependencies=[Depends(core.app_auth)], tags=['actuators'])
def actuator(aid: str):
    with core.conn() as db:
        r = db.execute('SELECT * FROM actuators WHERE id=?', (aid,)).fetchone()
    if r is None or aid in RETIRED_ACTUATORS:
        raise HTTPException(404, 'Actuator not found')
    return actuator_row(r)


@router.put('/actuators/{aid}', dependencies=[Depends(core.app_auth)], tags=['actuators'])
def actuator_update(aid: str, body: ActuatorUpdate):
    with core.conn() as db:
        if aid in RETIRED_ACTUATORS or not db.execute('UPDATE actuators SET enabled=? WHERE id=?', (int(body.enabled), aid)).rowcount:
            raise HTTPException(404, 'Actuator not found')
    return actuator(aid)


# ----------------------------------------------------------------------------------- commands

class WaterZoneArgs(core.Strict):
    zone_id: int
    duration_s: int = Field(ge=1, le=MAX_RUN_S)
    source: Literal['water', 'fert'] = 'water'


class SetActuatorArgs(core.Strict):
    actuator: str = Field(min_length=1, max_length=16)
    on: bool
    duration_s: int | None = Field(default=None, ge=1, le=MAX_RUN_S)

    @model_validator(mode='after')
    def check(self):
        if self.on and self.duration_s is None:
            raise ValueError('duration_s is required when on=true')
        return self


class RefillTankArgs(core.Strict):
    duration_s: int = Field(ge=1, le=MAX_REFILL_S)


class NoArgs(core.Strict):
    pass


COMMAND_ARGS = {'water_zone': WaterZoneArgs, 'stop_all': NoArgs, 'set_actuator': SetActuatorArgs, 'reset_lockout': NoArgs,
                'refill_tank': RefillTankArgs}


class CommandIn(core.Strict):
    device_id: str = Field(min_length=1, max_length=64)
    type: Literal['water_zone', 'stop_all', 'set_actuator', 'reset_lockout', 'refill_tank']
    args: dict = Field(default_factory=dict)
    ttl_s: int = Field(default=120, ge=10, le=600)

    @model_validator(mode='after')
    def check_args(self):
        self.args = COMMAND_ARGS[self.type].model_validate(self.args).model_dump(exclude_none=True)
        return self


class Ack(core.Strict):
    result: Literal['done', 'rejected', 'failed']
    detail: str = Field(default='', max_length=500)


@router.post('/commands', status_code=201, tags=['commands'])
def command_create(body: CommandIn, who: str = Depends(core.app_auth)):
    now = time.time()
    with core.LOCK, core.conn() as db:
        require_pi(db, body.device_id)
        if body.type == 'water_zone' and not db.execute('SELECT 1 FROM zones WHERE id=?', (body.args['zone_id'],)).fetchone():
            raise HTTPException(422, f"Unknown zone {body.args['zone_id']}")
        needs = {'set_actuator': body.args.get('actuator'), 'refill_tank': 'P2'}.get(body.type)
        if needs:
            a = db.execute('SELECT enabled FROM actuators WHERE id=?', (needs,)).fetchone()
            if a is None or needs in RETIRED_ACTUATORS:
                raise HTTPException(422, f"Unknown actuator {needs}")
            if not a['enabled']:
                raise HTTPException(409, f"Actuator {needs} is disabled")
        cur = db.execute(
            'INSERT INTO commands(device_id,type,args,status,requested_by,created_at,expires_at) VALUES(?,?,?,?,?,?,?)',
            (body.device_id, body.type, json.dumps(body.args), 'queued', who, now, now + body.ttl_s))
        return get_command(db, cur.lastrowid)


@router.get('/commands', dependencies=[Depends(core.app_auth)], tags=['commands'])
def command_list(device_id: str | None = None, status: str | None = None, limit: int = 50):
    if not 1 <= limit <= 200:
        raise HTTPException(422, 'limit must be 1..200')
    query, params = 'SELECT * FROM commands WHERE 1=1', []
    if device_id:
        query += ' AND device_id=?'; params.append(device_id)
    if status:
        query += ' AND status=?'; params.append(status)
    with core.conn() as db:
        return [command_row(r) for r in db.execute(query + ' ORDER BY id DESC LIMIT ?', (*params, limit))]


@router.get('/commands/{cid}', dependencies=[Depends(core.app_auth)], tags=['commands'])
def command_get(cid: int):
    with core.conn() as db:
        return get_command(db, cid)


@router.post('/commands/{cid}/cancel', dependencies=[Depends(core.app_auth)], tags=['commands'])
def command_cancel(cid: int):
    with core.LOCK, core.conn() as db:
        cmd = get_command(db, cid)
        if cmd['status'] != 'queued':
            raise HTTPException(409, f"Command is {cmd['status']}; only queued commands can be cancelled")
        db.execute("UPDATE commands SET status='cancelled' WHERE id=?", (cid,))
        return get_command(db, cid)


@router.get('/devices/{device_id}/commands', dependencies=[Depends(core.device_auth)], tags=['pi'])
def command_poll(device_id: str):
    """Un-ACKed, unexpired commands for this Pi, oldest first. Safe to repeat: they come back until ACKed."""
    now = time.time()
    with core.LOCK, core.conn() as db:
        require_pi(db, device_id)
        ids = [r['id'] for r in db.execute(
            "SELECT id FROM commands WHERE device_id=? AND status IN ('queued','delivered') AND expires_at>? ORDER BY id LIMIT ?",
            (device_id, now, POLL_LIMIT))]
        if ids:
            marks = ','.join('?' * len(ids))
            db.execute(f"UPDATE commands SET status='delivered', delivered_at=COALESCE(delivered_at,?), "
                       f"delivery_count=delivery_count+1 WHERE id IN ({marks})", (now, *ids))
        db.execute('UPDATE devices SET last_seen=? WHERE id=?', (now, device_id))
        commands = [get_command(db, i) for i in ids]
    return {'commands': commands, 'server_time': now}


@router.post('/devices/{device_id}/commands/{cid}/ack', dependencies=[Depends(core.device_auth)], tags=['pi'])
def command_ack(device_id: str, cid: int, body: Ack):
    now = time.time()
    with core.LOCK, core.conn() as db:
        require_pi(db, device_id)
        r = db.execute('SELECT * FROM commands WHERE id=? AND device_id=?', (cid, device_id)).fetchone()
        if r is None:
            raise HTTPException(404, 'Command not found for this device')
        status = r['status']
        if status in RESULTS:
            if status == body.result:
                return dict(command_row(r), duplicate=True)
            raise HTTPException(409, f'Command already ACKed as {status}')
        if status == 'cancelled':
            raise HTTPException(409, 'Command was cancelled')
        # queued / delivered / expired: record what the Pi says happened.
        db.execute('UPDATE commands SET status=?, acked_at=?, result_detail=?, delivered_at=COALESCE(delivered_at,?) WHERE id=?',
                   (body.result, now, body.detail, now, cid))
        db.execute('UPDATE devices SET last_seen=? WHERE id=?', (now, device_id))
        return dict(get_command(db, cid), duplicate=False)


# ---------------------------------------------------------------------------- telemetry batch

class RecordBase(core.Strict):
    id: str = Field(min_length=1, max_length=64)
    at: float = Field(allow_inf_nan=False)


class SoilMoisture(RecordBase):
    kind: Literal['soil_moisture']
    zone_id: int
    node_id: str = Field(min_length=1, max_length=64)
    sensor_id: str = Field(min_length=1, max_length=64)
    value: float = Field(ge=0, le=100, allow_inf_nan=False)


class TankLevel(RecordBase):
    kind: Literal['tank_level']
    sensor_id: str = Field(min_length=1, max_length=64)
    value: float = Field(ge=0, le=100, allow_inf_nan=False)


class FlowRecord(RecordBase):
    kind: Literal['flow']
    lpm: float = Field(ge=0, le=1000, allow_inf_nan=False)
    litres_total: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ActuatorState(RecordBase):
    kind: Literal['actuator_state']
    actuator: str = Field(min_length=1, max_length=16)
    on: bool


class EdgeEvent(RecordBase):
    kind: Literal['event']
    severity: Literal['info', 'warning', 'high', 'critical']
    message: str = Field(min_length=1, max_length=500)
    alert: Literal[tuple(core.EVENT_SEVERITY)] | None = None
    zone_id: int | None = None


Record = Annotated[Union[SoilMoisture, TankLevel, FlowRecord, ActuatorState, EdgeEvent], Field(discriminator='kind')]


class Batch(core.Strict):
    records: list[Record] = Field(min_length=1, max_length=500)


def record_problem(rec, now, zones, actuator_ids):
    if rec.at < EARLIEST_AT or rec.at > now + MAX_FUTURE_S:
        return f'at {rec.at} outside the accepted range (Pi clock not synced?)'
    zone_id = getattr(rec, 'zone_id', None)
    if zone_id is not None and zone_id not in zones:
        return f'unknown zone {zone_id}'
    if rec.kind == 'actuator_state' and rec.actuator not in actuator_ids:
        return f'unknown actuator {rec.actuator}'
    return None


@router.post('/devices/{device_id}/telemetry/batch', dependencies=[Depends(core.device_auth)], tags=['pi'])
def telemetry_batch(device_id: str, body: Batch):
    now = time.time()
    low_pct = float(core.setting('low_water_level_pct'))
    accepted, duplicates, rejected = 0, 0, []
    moisture_peaks, low_tanks, alerts = {}, [], []
    with core.conn() as db:   # one transaction: the whole batch is stored, or none of it
        require_pi(db, device_id)
        zones = {r['id'] for r in db.execute('SELECT id FROM zones')}
        actuator_ids = {r['id'] for r in db.execute('SELECT id FROM actuators')} | set(RETIRED_ACTUATORS)
        for rec in body.records:
            problem = record_problem(rec, now, zones, actuator_ids)
            if problem:
                rejected.append({'id': rec.id, 'error': problem})
                continue
            cur = db.execute('INSERT OR IGNORE INTO telemetry_records(device_id,record_id,kind,at,received_at,payload) VALUES(?,?,?,?,?,?)',
                             (device_id, rec.id, rec.kind, rec.at, now, rec.model_dump_json()))
            if not cur.rowcount:
                duplicates += 1   # already stored (re-sent batch, or twice in this one): no side effects again
                continue
            accepted += 1
            if rec.kind == 'soil_moisture':
                db.execute('INSERT INTO readings(zone_id,node_id,sensor_id,moisture,received_at) VALUES(?,?,?,?,?)',
                           (rec.zone_id, rec.node_id, rec.sensor_id, rec.value, rec.at))
                moisture_peaks[rec.zone_id] = max(rec.value, moisture_peaks.get(rec.zone_id, 0))
            elif rec.kind == 'tank_level':
                db.execute('INSERT INTO water_levels(device_id,sensor_id,level_pct,received_at) VALUES(?,?,?,?)',
                           (device_id, rec.sensor_id, rec.value, rec.at))
                if rec.value < low_pct:
                    low_tanks.append(rec)
            elif rec.kind == 'actuator_state':
                db.execute('UPDATE actuators SET state=?, state_at=?, state_received_at=? WHERE id=? AND (state_at IS NULL OR state_at<=?)',
                           ('on' if rec.on else 'off', rec.at, now, rec.actuator, rec.at))
            elif rec.kind == 'event' and rec.alert:
                alerts.append((rec.alert, rec.zone_id, rec.message))
        db.execute('UPDATE devices SET last_seen=? WHERE id=?', (now, device_id))
    # Alerts after the commit: notify() opens its own connection.
    for kind, zone_id, message in alerts:
        core.notify(kind, zone_id, message)
    if low_tanks:
        lowest = min(low_tanks, key=lambda r: r.value)
        core.notify_once_per_hour('low_water_level', None, f'Water level {lowest.value}% on {lowest.sensor_id}', now)
    for zone_id, peak in moisture_peaks.items():
        bands = core.thresholds(core.zone(zone_id))
        if bands is not None and peak > bands[1]:
            core.notify_once_per_hour('excessive_moisture', zone_id, 'Moisture exceeds configured upper threshold', now)
    return {'accepted': accepted, 'duplicates': duplicates, 'rejected': rejected, 'received_at': now}


# --------------------------------------------------------------------------------- thresholds

class ThresholdsIn(core.Strict):
    low: float = Field(ge=0, le=100, allow_inf_nan=False)    # Pi starts watering below this (edge dry_pct)
    high: float = Field(ge=0, le=100, allow_inf_nan=False)   # wet enough: stop / "excessive moisture" alert above

    @model_validator(mode='after')
    def check(self):
        if self.high - self.low < MIN_THRESHOLD_GAP:
            raise ValueError(f'high must be at least {MIN_THRESHOLD_GAP} points above low')
        return self


def thresholds_row(z):
    effective = core.thresholds(z)
    return {'zone_id': z['id'], 'name': z['name'], 'low': z['low'], 'high': z['high'],
            'plant_id': z['plant_id'], 'growth_stage': z['growth_stage'],
            'effective': None if effective is None else {'low': effective[0], 'high': effective[1]},
            'source': 'plant_stage' if z['plant_id'] else 'zone',
            'updated_at': z.get('thresholds_updated_at'), 'updated_by': z.get('thresholds_updated_by')}


@router.get('/zones/{zid}/thresholds', dependencies=[Depends(core.app_auth)], tags=['thresholds'])
def thresholds_get(zid: int):
    return thresholds_row(core.zone(zid))


@router.put('/zones/{zid}/thresholds', tags=['thresholds'])
def thresholds_put(zid: int, body: ThresholdsIn, who: str = Depends(core.app_auth)):
    """Changes only low/high. Unlike PUT /zones/{id} it never touches a running session or other zone fields."""
    now = time.time()
    with core.LOCK:
        z = core.zone(zid)
        if z['plant_id']:
            raise HTTPException(409, f"Zone {zid} uses the thresholds of plant {z['plant_id']} "
                                     f"(stage {z['growth_stage']}); change them with PUT /plants/{z['plant_id']}/stages")
        with core.conn() as db:
            db.execute('UPDATE zones SET low=?, high=?, thresholds_updated_at=?, thresholds_updated_by=? WHERE id=?',
                       (body.low, body.high, now, who, zid))
        core.record_event(zid, 'config', f"thresholds {z['low']:g}/{z['high']:g} -> {body.low:g}/{body.high:g} by {who}", now)
    return thresholds_row(core.zone(zid))


# ------------------------------------------------------------------- water tank refill levels

class RefillLevelsIn(core.Strict):
    start_pct: float = Field(ge=REFILL_START_RANGE[0], le=REFILL_START_RANGE[1], allow_inf_nan=False)   # P2 starts at or below
    stop_pct: float = Field(ge=REFILL_STOP_RANGE[0], le=REFILL_STOP_RANGE[1], allow_inf_nan=False)      # P2 stops at or above

    @model_validator(mode='after')
    def check(self):
        if self.stop_pct - self.start_pct < MIN_REFILL_GAP:
            raise ValueError(f'stop_pct must be at least {MIN_REFILL_GAP} points above start_pct')
        return self


def refill_levels_row(db, device_id):
    r = db.execute('SELECT * FROM refill_levels WHERE device_id=?', (device_id,)).fetchone()
    return dict(r) if r else {'device_id': device_id, 'start_pct': REFILL_START, 'stop_pct': REFILL_STOP,
                              'updated_at': None, 'updated_by': None}


@router.get('/devices/{device_id}/refill-levels', dependencies=[Depends(core.app_auth)], tags=['refill levels'])
def refill_levels_get(device_id: str):
    with core.conn() as db:
        require_pi(db, device_id)
        return refill_levels_row(db, device_id)


@router.put('/devices/{device_id}/refill-levels', tags=['refill levels'])
def refill_levels_put(device_id: str, body: RefillLevelsIn, who: str = Depends(core.app_auth)):
    """Stores the levels only: no command is queued and nothing is switched. The Pi reads them and decides."""
    now = time.time()
    with core.LOCK:
        with core.conn() as db:
            require_pi(db, device_id)
            old = refill_levels_row(db, device_id)
            db.execute('INSERT OR REPLACE INTO refill_levels(device_id,start_pct,stop_pct,updated_at,updated_by) VALUES(?,?,?,?,?)',
                       (device_id, body.start_pct, body.stop_pct, now, who))
            new = refill_levels_row(db, device_id)
        core.record_event(None, 'config', f"{device_id} refill levels {old['start_pct']:g}/{old['stop_pct']:g} -> "
                                          f"{body.start_pct:g}/{body.stop_pct:g} by {who}", now)
    return new


@router.get('/devices/{device_id}/config', dependencies=[Depends(core.device_auth)], tags=['pi'])
def device_config(device_id: str):
    """Read-only config for the Pi. `version` is a hash of the content: same version = nothing changed.
    A zone's `low`/`high` are null when its plant stage has no thresholds yet: the Pi keeps its own default."""
    now = time.time()
    with core.conn() as db:
        require_pi(db, device_id)
        rows = [dict(r) for r in db.execute('SELECT * FROM zones ORDER BY id')]
        levels = refill_levels_row(db, device_id)
        db.execute('UPDATE devices SET last_seen=? WHERE id=?', (now, device_id))
    refill = {k: levels[k] for k in ('start_pct', 'stop_pct', 'updated_at')}
    zones = []
    for z in rows:
        effective = core.thresholds(z)
        zones.append({'zone_id': z['id'], 'name': z['name'], 'mode': z['mode'],
                      'low': None if effective is None else effective[0],
                      'high': None if effective is None else effective[1],
                      'updated_at': z.get('thresholds_updated_at')})
    version = hashlib.sha256(json.dumps({'zones': zones, 'refill': refill}, sort_keys=True).encode()).hexdigest()[:16]
    return {'device_id': device_id, 'version': version, 'zones': zones, 'refill': refill, 'server_time': now}
