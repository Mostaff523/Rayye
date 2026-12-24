"""v0.4 control plane: actuator registry, command queue + ACK, telemetry batches, Firebase auth."""
import datetime as dt
import time

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from app import main as m
from app.firebase_auth import FirebaseVerifier

PROJECT = 'rayye-test'
PI = 'rayyeport'
DEVICE = {'Authorization': 'Bearer test-token'}


def make_cert(key):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test')])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CERTS = {'kid-1': make_cert(KEY)}


def id_token(uid='uid-ok', key=KEY, kid='kid-1', **over):
    now = int(time.time())
    claims = {'iss': f'https://securetoken.google.com/{PROJECT}', 'aud': PROJECT, 'sub': uid,
              'iat': now, 'exp': now + 3600, 'auth_time': now}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm='RS256', headers={'kid': kid})


def user(**kw):
    return {'Authorization': f'Bearer {id_token(**kw)}'}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(m, 'DB', str(tmp_path / 'test.db'))
    monkeypatch.setattr(m, 'TOKEN', 'test-token')
    monkeypatch.setattr(m, 'FIREBASE_PROJECT_ID', PROJECT)
    monkeypatch.setattr(m, 'FIREBASE_ALLOWED_UIDS', {'uid-ok'})
    monkeypatch.setattr(m, 'FIREBASE', FirebaseVerifier(fetch=lambda: (CERTS, 3600)))
    m.ACTIVE.clear()
    with TestClient(m.app) as c:
        assert c.post('/devices', headers=DEVICE, json={'id': PI, 'kind': 'raspberry-pi', 'transport': 'wifi'}).status_code == 201
        yield c
    m.ACTIVE.clear()


def queue(c, type='water_zone', args=None, headers=None, **extra):
    body = {'device_id': PI, 'type': type, 'args': {'zone_id': 1, 'duration_s': 60} if args is None else args, **extra}
    return c.post('/commands', headers=headers or user(), json=body)


def poll(c):
    r = c.get(f'/devices/{PI}/commands', headers=DEVICE)
    assert r.status_code == 200
    return r.json()['commands']


def ack(c, cid, result='done', detail=''):
    return c.post(f'/devices/{PI}/commands/{cid}/ack', headers=DEVICE, json={'result': result, 'detail': detail})


# ------------------------------------------------------------------------------- Firebase auth

def test_firebase_user_can_use_app_routes(client):
    assert client.get('/zones', headers=user()).status_code == 200
    assert client.get('/actuators', headers=user()).status_code == 200


@pytest.mark.parametrize('headers,code', [
    ({}, 401),
    ({'Authorization': 'Bearer not-a-jwt'}, 401),
    (None, 403),  # valid token, UID not on the allowlist
])
def test_app_route_refusals(client, headers, code):
    if headers is None:
        headers = user(uid='stranger')
    assert client.get('/zones', headers=headers).status_code == code


@pytest.mark.parametrize('kw', [
    {'key': OTHER_KEY},                                           # forged signature
    {'kid': 'unknown'},                                           # unknown signing key
    {'aud': 'other-project'},
    {'iss': 'https://securetoken.google.com/other-project'},
    {'exp': int(time.time()) - 120, 'iat': int(time.time()) - 4000},   # expired
    {'auth_time': int(time.time()) + 3600},                       # authenticated in the future
    {'sub': ''},
])
def test_bad_firebase_tokens_rejected(client, kw):
    assert client.get('/zones', headers=user(**kw)).status_code == 401


def test_empty_allowlist_refuses_everyone(client, monkeypatch):
    monkeypatch.setattr(m, 'FIREBASE_ALLOWED_UIDS', set())
    assert client.get('/zones', headers=user()).status_code == 403


def test_firebase_users_cannot_use_device_routes(client):
    h = user()
    assert client.post(f'/devices/{PI}/heartbeat', headers=h).status_code == 401
    assert client.get(f'/devices/{PI}/commands', headers=h).status_code == 401
    assert client.post(f'/devices/{PI}/telemetry/batch', headers=h, json={'records': []}).status_code == 401
    assert client.post(f'/devices/{PI}/commands/1/ack', headers=h, json={'result': 'done'}).status_code == 401


def test_certs_unreachable_is_503_but_cached_keys_survive(client, monkeypatch):
    def down():
        raise OSError('network down')
    monkeypatch.setattr(m, 'FIREBASE', FirebaseVerifier(fetch=down))
    assert client.get('/zones', headers=user()).status_code == 503
    # With keys cached, a failed refresh keeps the old keys.
    calls = []
    def flaky():
        calls.append(1)
        if len(calls) > 1:
            raise OSError('down')
        return CERTS, 0   # max-age 0: refresh on every request
    monkeypatch.setattr(m, 'FIREBASE', FirebaseVerifier(fetch=flaky))
    assert client.get('/zones', headers=user()).status_code == 200
    assert client.get('/zones', headers=user()).status_code == 200
    assert len(calls) == 2


def test_websocket_accepts_firebase_token(client):
    with client.websocket_connect('/ws/live') as ws:
        ws.send_json({'token': id_token()})
        assert ws.receive_json()['type'] == 'status'


# ----------------------------------------------------------------------------- actuators

def test_actuator_registry_seeded(client):
    rows = client.get('/actuators', headers=user()).json()
    assert [a['id'] for a in rows] == ['SV1', 'SV2', 'SV3', 'SV4', 'P1', 'P2']
    by_id = {a['id']: a for a in rows}
    assert by_id['SV3']['zone_id'] == 1 and by_id['SV4']['zone_id'] == 2
    assert by_id['P1']['kind'] == 'pump'
    assert all(a['state'] is None and a['enabled'] is True for a in rows)
    assert client.get('/actuators/XX', headers=user()).status_code == 404


def test_retired_mv1_is_hidden_but_its_history_still_loads(client):
    # A database from before 2026-12-24 still has the MV1 row; it is not deleted, only no longer offered.
    with m.conn() as db:
        db.execute("INSERT INTO actuators(id,kind,controller,role,state,state_at) "
                   "VALUES('MV1','motorised-valve','tuya','main line after P1','off',1766000000)")
    assert 'MV1' not in [a['id'] for a in client.get('/actuators', headers=user()).json()]
    assert client.get('/actuators/MV1', headers=user()).status_code == 404
    assert client.put('/actuators/MV1', headers=user(), json={'enabled': False}).status_code == 404
    assert queue(client, 'set_actuator', {'actuator': 'MV1', 'on': True, 'duration_s': 10}).status_code == 422
    m.init()
    with m.conn() as db:
        row = db.execute("SELECT state,enabled FROM actuators WHERE id='MV1'").fetchone()
    assert (row['state'], row['enabled']) == ('off', 1), 'the old row is left as it was'


def test_mv1_records_from_an_older_pi_are_stored(client):
    # The Pi may still run code that reports MV1, or upload records queued before the update.
    now = time.time()
    r = batch(client, [{'id': 'm1', 'kind': 'actuator_state', 'at': now, 'actuator': 'MV1', 'on': True},
                       {'id': 'm2', 'kind': 'event', 'at': now, 'severity': 'critical', 'message': 'lockout: MV1 failed',
                        'alert': 'actuator_failure'}]).json()
    assert (r['accepted'], r['rejected']) == (2, [])
    assert counts()['telemetry_records'] == 2
    assert 'lockout: MV1 failed' in [n['message'] for n in client.get('/notifications', headers=user()).json()]


def test_disabled_actuator_refuses_manual_command(client):
    assert client.put('/actuators/P2', headers=user(), json={'enabled': False}).json()['enabled'] is False
    r = queue(client, 'set_actuator', {'actuator': 'P2', 'on': True, 'duration_s': 10})
    assert r.status_code == 409


# ----------------------------------------------------------------------------- commands

def test_command_lifecycle(client):
    r = queue(client)
    assert r.status_code == 201
    cmd = r.json()
    assert cmd['status'] == 'queued' and cmd['requested_by'] == 'firebase:uid-ok'
    assert cmd['args'] == {'zone_id': 1, 'duration_s': 60, 'source': 'water'}
    assert cmd['expires_at'] - cmd['created_at'] == pytest.approx(120)

    first = poll(client)
    assert [c['id'] for c in first] == [cmd['id']]
    assert first[0]['status'] == 'delivered' and first[0]['delivery_count'] == 1
    # Not ACKed yet: it comes back on the next poll (the Pi must not run it twice).
    again = poll(client)
    assert again[0]['delivery_count'] == 2 and again[0]['delivered_at'] == first[0]['delivered_at']

    r = ack(client, cmd['id'], 'done', 'zone 1 watering 60 s')
    assert r.status_code == 200 and r.json()['duplicate'] is False
    assert poll(client) == []
    got = client.get(f"/commands/{cmd['id']}", headers=user()).json()
    assert got['status'] == 'done' and got['result_detail'] == 'zone 1 watering 60 s'


def test_ack_is_idempotent(client):
    cid = queue(client).json()['id']
    poll(client)
    assert ack(client, cid, 'rejected', 'interlock').status_code == 200
    again = ack(client, cid, 'rejected', 'interlock')
    assert again.status_code == 200 and again.json()['duplicate'] is True
    assert ack(client, cid, 'done').status_code == 409
    assert client.get(f'/commands/{cid}', headers=user()).json()['status'] == 'rejected'


def test_ack_wrong_device_or_unknown(client):
    cid = queue(client).json()['id']
    client.post('/devices', headers=DEVICE, json={'id': 'pi-2', 'kind': 'raspberry-pi', 'transport': 'wifi'})
    assert client.post(f'/devices/pi-2/commands/{cid}/ack', headers=DEVICE, json={'result': 'done'}).status_code == 404
    assert ack(client, 9999).status_code == 404
    assert client.get('/devices/pi-2/commands', headers=DEVICE).json()['commands'] == []
    assert client.get('/devices/mega-1/commands', headers=DEVICE).status_code == 404   # not a Pi


def test_commands_expire(client, monkeypatch):
    cmd = queue(client, ttl_s=10).json()
    later = cmd['created_at'] + 11
    monkeypatch.setattr(m.time, 'time', lambda: later)
    assert poll(client) == []
    m.tick(later)
    assert client.get(f"/commands/{cmd['id']}", headers=user()).json()['status'] == 'expired'
    # A late ACK is still recorded: what the Pi did wins.
    assert ack(client, cmd['id'], 'done').json()['status'] == 'done'


def test_cancel_only_while_queued(client):
    a = queue(client).json()['id']
    assert client.post(f'/commands/{a}/cancel', headers=user()).json()['status'] == 'cancelled'
    assert poll(client) == []
    assert ack(client, a).status_code == 409
    b = queue(client).json()['id']
    poll(client)
    assert client.post(f'/commands/{b}/cancel', headers=user()).status_code == 409


def test_poll_order_and_limit(client):
    ids = [queue(client, 'stop_all', {}).json()['id'] for _ in range(25)]
    got = poll(client)
    assert [c['id'] for c in got] == ids[:20]


@pytest.mark.parametrize('type,args,code', [
    ('water_zone', {'zone_id': 1}, 422),                                  # duration missing
    ('water_zone', {'zone_id': 1, 'duration_s': 601}, 422),               # over the 600 s Pi cap
    ('water_zone', {'zone_id': 9, 'duration_s': 60}, 422),                # unknown zone
    ('water_zone', {'zone_id': 1, 'duration_s': 60, 'source': 'x'}, 422),
    ('set_actuator', {'actuator': 'P1', 'on': True}, 422),                # on needs a duration
    ('set_actuator', {'actuator': 'XX', 'on': False}, 422),
    ('stop_all', {'extra': 1}, 422),
    ('open_floodgates', {}, 422),
    ('set_actuator', {'actuator': 'SV3', 'on': False}, 201),
    ('reset_lockout', {}, 201),
    ('refill_tank', {'duration_s': 300}, 201),                            # P2 cap is inclusive
    ('refill_tank', {'duration_s': 1}, 201),
    ('refill_tank', {'duration_s': 301}, 422),                            # over the 300 s P2 refill cap
    ('refill_tank', {'duration_s': 0}, 422),
    ('refill_tank', {}, 422),                                             # duration missing
    ('refill_tank', {'duration_s': 60, 'tank': 'fert'}, 422),             # no other args
])
def test_command_validation(client, type, args, code):
    assert queue(client, type, args).status_code == code


def test_refill_tank_lifecycle(client):
    cmd = queue(client, 'refill_tank', {'duration_s': 120}).json()
    assert cmd['type'] == 'refill_tank' and cmd['args'] == {'duration_s': 120} and cmd['status'] == 'queued'
    assert cmd['expires_at'] - cmd['created_at'] == pytest.approx(120)
    got = poll(client)
    assert [(c['id'], c['type'], c['args']) for c in got] == [(cmd['id'], 'refill_tank', {'duration_s': 120})]
    assert ack(client, cmd['id'], 'done', 'P2 refill started').json()['status'] == 'done'
    assert poll(client) == []
    assert ack(client, cmd['id'], 'done').json()['duplicate'] is True


def test_refill_tank_rejected_and_expired(client, monkeypatch):
    a = queue(client, 'refill_tank', {'duration_s': 60}).json()['id']
    poll(client)
    assert ack(client, a, 'rejected', 'zone run active').json()['result_detail'] == 'zone run active'
    b = queue(client, 'refill_tank', {'duration_s': 60}, ttl_s=10).json()
    later = b['created_at'] + 11
    monkeypatch.setattr(m.time, 'time', lambda: later)
    assert poll(client) == []
    m.tick(later)
    assert client.get(f"/commands/{b['id']}", headers=user()).json()['status'] == 'expired'


def test_refill_tank_refused_while_p2_disabled(client):
    client.put('/actuators/P2', headers=user(), json={'enabled': False})
    assert queue(client, 'refill_tank', {'duration_s': 60}).status_code == 409
    client.put('/actuators/P2', headers=user(), json={'enabled': True})
    assert queue(client, 'refill_tank', {'duration_s': 60}).status_code == 201


def test_command_needs_registered_pi(client):
    r = client.post('/commands', headers=user(), json={'device_id': 'nope', 'type': 'stop_all'})
    assert r.status_code == 404


def test_device_token_can_queue_as_admin(client):
    assert queue(client, headers=DEVICE).json()['requested_by'] == 'device-token'


def test_command_list_filters(client):
    a = queue(client).json()['id']
    queue(client, 'stop_all', {})
    client.post(f'/commands/{a}/cancel', headers=user())
    rows = client.get('/commands?status=cancelled', headers=user()).json()
    assert [r['id'] for r in rows] == [a]
    assert len(client.get(f'/commands?device_id={PI}', headers=user()).json()) == 2


# ----------------------------------------------------------------------------- telemetry batch

def batch(c, records):
    return c.post(f'/devices/{PI}/telemetry/batch', headers=DEVICE, json={'records': records})


def sample(now):
    return [
        {'id': 'db1-1', 'kind': 'soil_moisture', 'at': now - 30, 'zone_id': 1, 'node_id': 'esp32-1', 'sensor_id': 'SM1A', 'value': 40},
        {'id': 'db1-2', 'kind': 'soil_moisture', 'at': now - 30, 'zone_id': 1, 'node_id': 'esp32-1', 'sensor_id': 'SM1B', 'value': 44},
        {'id': 'db1-3', 'kind': 'tank_level', 'at': now - 20, 'sensor_id': 'tank-water', 'value': 60},
        {'id': 'db1-4', 'kind': 'flow', 'at': now - 10, 'lpm': 2.1, 'litres_total': 3.5},
        {'id': 'db1-5', 'kind': 'actuator_state', 'at': now - 5, 'actuator': 'P1', 'on': True},
        {'id': 'db1-6', 'kind': 'event', 'at': now - 1, 'severity': 'critical', 'message': 'lockout: no flow', 'alert': 'actuator_failure'},
    ]


def counts():
    with m.conn() as db:
        return {t: db.execute(f'SELECT COUNT(*) n FROM {t}').fetchone()['n']
                for t in ('telemetry_records', 'readings', 'water_levels', 'notifications')}


def test_batch_stores_and_applies(client):
    now = time.time()
    r = batch(client, sample(now))
    assert r.status_code == 200
    assert r.json()['accepted'] == 6 and r.json()['duplicates'] == 0 and r.json()['rejected'] == []
    p1 = client.get('/actuators/P1', headers=user()).json()
    assert p1['state'] == 'on' and p1['state_at'] == pytest.approx(now - 5)
    zone1 = client.get('/status', headers=user()).json()['zones'][0]
    assert zone1['moisture'] == pytest.approx(42)
    alerts = [n for n in client.get('/notifications', headers=user()).json() if n['event_type'] == 'actuator_failure']
    assert len(alerts) == 1 and alerts[0]['message'] == 'lockout: no flow'
    devices = {d['id']: d for d in client.get('/devices', headers=DEVICE).json()}
    assert devices[PI]['last_seen'] is not None


def test_batch_retry_creates_no_duplicates(client):
    now = time.time()
    records = sample(now)
    batch(client, records)
    before = counts()
    r = batch(client, records)          # the Pi never got the first 200 and re-sends
    assert r.json() == {**r.json(), 'accepted': 0, 'duplicates': 6, 'rejected': []}
    assert counts() == before
    # Overlapping batch: 2 old + 1 new.
    extra = {'id': 'db1-7', 'kind': 'flow', 'at': now, 'lpm': 0.0}
    r = batch(client, records[:2] + [extra])
    assert r.json()['accepted'] == 1 and r.json()['duplicates'] == 2
    # The same id twice inside one batch counts once.
    twin = {'id': 'db1-8', 'kind': 'flow', 'at': now, 'lpm': 1.0}
    assert batch(client, [twin, twin]).json()['accepted'] == 1


def test_batch_rejects_unusable_records_individually(client):
    now = time.time()
    good = {'id': 'ok', 'kind': 'flow', 'at': now, 'lpm': 1.0}
    bad = [
        {'id': 'b1', 'kind': 'soil_moisture', 'at': now, 'zone_id': 9, 'node_id': 'n', 'sensor_id': 's', 'value': 1},
        {'id': 'b2', 'kind': 'actuator_state', 'at': now, 'actuator': 'SV9', 'on': False},
        {'id': 'b3', 'kind': 'flow', 'at': 100.0, 'lpm': 1.0},          # Pi clock never synced
        {'id': 'b4', 'kind': 'flow', 'at': now + 3600, 'lpm': 1.0},
    ]
    r = batch(client, [good] + bad).json()
    assert r['accepted'] == 1
    assert [x['id'] for x in r['rejected']] == ['b1', 'b2', 'b3', 'b4']
    assert counts()['telemetry_records'] == 1


@pytest.mark.parametrize('records', [
    [],
    [{'id': 'x', 'kind': 'weather', 'at': 1.0}],
    [{'id': 'x', 'kind': 'flow', 'at': 1.0e9 * 2, 'lpm': 'fast'}],
    [{'id': 'x', 'kind': 'tank_level', 'at': 1.0e9 * 2, 'sensor_id': 't', 'value': 140}],
    [{'kind': 'flow', 'at': 1.0e9 * 2, 'lpm': 1}],                       # no id
])
def test_malformed_batch_is_422_and_stores_nothing(client, records):
    good = {'id': 'g', 'kind': 'flow', 'at': time.time(), 'lpm': 1.0}
    assert batch(client, [good] + records if records else []).status_code == 422
    assert counts()['telemetry_records'] == 0


def test_batch_older_state_does_not_overwrite_newer(client):
    now = time.time()
    batch(client, [{'id': 'a', 'kind': 'actuator_state', 'at': now, 'actuator': 'SV1', 'on': True}])
    batch(client, [{'id': 'b', 'kind': 'actuator_state', 'at': now - 60, 'actuator': 'SV1', 'on': False}])
    assert client.get('/actuators/SV1', headers=user()).json()['state'] == 'on'


def test_batch_low_tank_alerts_once(client):
    now = time.time()
    batch(client, [{'id': 't1', 'kind': 'tank_level', 'at': now - 2, 'sensor_id': 'tank-water', 'value': 5}])
    batch(client, [{'id': 't2', 'kind': 'tank_level', 'at': now - 1, 'sensor_id': 'tank-water', 'value': 4}])
    lows = [n for n in client.get('/notifications', headers=user()).json() if n['event_type'] == 'low_water_level']
    assert len(lows) == 1


def test_late_old_reading_does_not_replace_newest(client):
    now = time.time()
    batch(client, [{'id': 'new', 'kind': 'soil_moisture', 'at': now, 'zone_id': 2, 'node_id': 'esp32-2', 'sensor_id': 'SM2A', 'value': 50}])
    batch(client, [{'id': 'old', 'kind': 'soil_moisture', 'at': now - 120, 'zone_id': 2, 'node_id': 'esp32-2', 'sensor_id': 'SM2A', 'value': 10}])
    assert client.get('/status', headers=user()).json()['zones'][1]['moisture'] == pytest.approx(50)


def test_batch_unregistered_device(client):
    r = client.post('/devices/ghost/telemetry/batch', headers=DEVICE,
                    json={'records': [{'id': 'x', 'kind': 'flow', 'at': time.time(), 'lpm': 1}]})
    assert r.status_code == 404
