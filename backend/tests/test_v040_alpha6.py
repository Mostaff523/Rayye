"""v0.4.0-alpha.6: alerts screen routes, watering thresholds (app writes, Pi reads), per-device tokens."""
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from app import device_tokens
from app import main as m
from test_v040_control import DEVICE, PI, ack, client, poll, queue, user  # noqa: F401  (client = fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import issue_device_token  # noqa: E402


def db():
    c = sqlite3.connect(m.DB)
    c.row_factory = sqlite3.Row
    return c


def issue(device_id=PI, rotate=False):
    with db() as c:
        return device_tokens.issue(c, device_id, rotate=rotate)


def bearer(token):
    return {'Authorization': f'Bearer {token}'}


def alerts(n):
    for i in range(n):
        m.notify('low_water_level', None, f'alert {i}')


# ------------------------------------------------------------------------------------ alerts

def test_notifications_list_filters_and_pages(client):
    alerts(5)
    rows = client.get('/notifications', headers=user()).json()
    ids = [r['id'] for r in rows]
    assert len(rows) == 5 and ids == sorted(ids, reverse=True)          # newest first (unchanged default)
    client.post(f'/notifications/{ids[0]}/read', headers=user())
    unread = client.get('/notifications?unread=true', headers=user()).json()
    assert [r['id'] for r in unread] == ids[1:]
    page = client.get(f'/notifications?limit=2&before_id={ids[1]}', headers=user()).json()
    assert [r['id'] for r in page] == ids[2:4]
    assert client.get('/notifications?limit=0', headers=user()).status_code == 422
    assert client.get('/notifications?limit=501', headers=user()).status_code == 422


def test_unread_count(client):
    alerts(3)
    m.notify('actuator_failure', None, 'lockout: no flow')
    body = client.get('/notifications/unread-count', headers=user()).json()
    assert body == {'unread': 4, 'by_type': {'low_water_level': 3, 'actuator_failure': 1},
                    'by_severity': {'high': 3, 'critical': 1}}


def test_mark_read_keeps_first_read_time(client, monkeypatch):
    # Patched clock: use the shared token (also accepted on app routes); a Firebase token would look expired.
    alerts(1)
    nid = client.get('/notifications', headers=DEVICE).json()[0]['id']
    monkeypatch.setattr(m.time, 'time', lambda: 2_000_000_000.0)
    assert client.post(f'/notifications/{nid}/read', headers=DEVICE).json() == {'read': nid}
    monkeypatch.setattr(m.time, 'time', lambda: 2_000_000_100.0)
    assert client.post(f'/notifications/{nid}/read', headers=DEVICE).status_code == 200
    assert client.get('/notifications', headers=DEVICE).json()[0]['read_at'] == 2_000_000_000.0
    assert client.post('/notifications/99999/read', headers=DEVICE).status_code == 404


def test_read_all_up_to_id_leaves_newer_alerts(client):
    alerts(3)
    ids = sorted(r['id'] for r in client.get('/notifications', headers=user()).json())
    r = client.post('/notifications/read-all', headers=user(), json={'up_to_id': ids[1]})
    assert r.json() == {'read': 2, 'up_to_id': ids[1]}
    assert [x['id'] for x in client.get('/notifications?unread=true', headers=user()).json()] == [ids[2]]
    # No body: clear everything still unread.
    assert client.post('/notifications/read-all', headers=user()).json() == {'read': 1, 'up_to_id': None}
    assert client.get('/notifications/unread-count', headers=user()).json()['unread'] == 0
    assert client.post('/notifications/read-all', headers=user(), json={'up_to_id': 0}).status_code == 422
    assert client.post('/notifications/read-all', headers=user(), json={'all': True}).status_code == 422


def test_alert_routes_need_app_auth(client):
    alerts(1)
    token = issue()
    for headers, code in [({}, 401), (user(uid='stranger'), 403), (bearer(token), 401)]:
        assert client.get('/notifications', headers=headers).status_code == code
        assert client.post('/notifications/read-all', headers=headers).status_code == code
    assert client.get('/notifications/unread-count', headers=user()).json()['unread'] == 1


# -------------------------------------------------------------------------------- thresholds

def test_thresholds_get_and_put(client):
    before = client.get('/zones', headers=user()).json()[0]
    got = client.get('/zones/1/thresholds', headers=user()).json()
    assert got['low'] == 30 and got['high'] == 55 and got['source'] == 'zone' and got['updated_at'] is None
    r = client.put('/zones/1/thresholds', headers=user(), json={'low': 25, 'high': 60})
    assert r.status_code == 200
    body = r.json()
    assert (body['low'], body['high']) == (25, 60) and body['effective'] == {'low': 25, 'high': 60}
    assert body['updated_by'] == 'firebase:uid-ok' and body['updated_at'] is not None
    after = client.get('/zones', headers=user()).json()[0]
    for key in ('name', 'mode', 'duration_seconds', 'max_duration_seconds', 'cooldown_seconds', 'daily_limit_liters'):
        assert after[key] == before[key]                     # only low/high change
    assert client.get('/zones', headers=user()).json()[1]['low'] == 30      # other zone untouched
    event = client.get('/events', headers=user()).json()[0]
    assert event['action'] == 'config' and '30/55 -> 25/60' in event['reason']


@pytest.mark.parametrize('body', [
    {'low': 50, 'high': 52},          # gap < 5 points
    {'low': 60, 'high': 40},
    {'low': -1, 'high': 50},
    {'low': 20, 'high': 101},
    {'low': 20},
    {'low': 20, 'high': 60, 'mode': 'auto'},
])
def test_thresholds_validation(client, body):
    assert client.put('/zones/1/thresholds', headers=user(), json=body).status_code == 422
    assert client.get('/zones/1/thresholds', headers=user()).json()['low'] == 30


def test_thresholds_unknown_zone_and_plant_zone(client):
    assert client.get('/zones/9/thresholds', headers=user()).status_code == 404
    assert client.put('/zones/9/thresholds', headers=user(), json={'low': 20, 'high': 60}).status_code == 404
    with db() as c:
        c.execute('UPDATE zones SET plant_id=1 WHERE id=2')
    r = client.put('/zones/2/thresholds', headers=user(), json={'low': 20, 'high': 60})
    assert r.status_code == 409 and '/plants/1/stages' in r.json()['detail']
    got = client.get('/zones/2/thresholds', headers=user()).json()
    assert got['source'] == 'plant_stage' and got['effective'] is None     # no stage band entered yet


def test_threshold_change_never_switches_anything(client):
    session = client.post('/zones/1/manual', headers=user(), json={}).json()    # simulated session
    states = client.get('/actuators', headers=user()).json()
    client.put('/zones/1/thresholds', headers=user(), json={'low': 20, 'high': 70})
    assert 1 in m.ACTIVE and m.ACTIVE[1]['session_id'] == session['session_id']   # PUT /zones would stop it
    assert client.get('/commands', headers=user()).json() == []                    # nothing queued for the Pi
    assert client.get('/actuators', headers=user()).json() == states


def test_pi_reads_config_and_version_changes(client):
    r = client.get(f'/devices/{PI}/config', headers=DEVICE)
    assert r.status_code == 200
    first = r.json()
    assert [(z['zone_id'], z['low'], z['high']) for z in first['zones']] == [(1, 30, 55), (2, 30, 55)]
    assert client.get(f'/devices/{PI}/config', headers=DEVICE).json()['version'] == first['version']
    client.put('/zones/1/thresholds', headers=user(), json={'low': 22, 'high': 58})
    second = client.get(f'/devices/{PI}/config', headers=DEVICE).json()
    assert second['version'] != first['version'] and second['zones'][0]['low'] == 22
    # Plant zone without a stage band: null = the Pi keeps its own default.
    with db() as c:
        c.execute('UPDATE zones SET plant_id=1 WHERE id=2')
    assert client.get(f'/devices/{PI}/config', headers=DEVICE).json()['zones'][1]['low'] is None


def test_config_route_is_device_only(client):
    assert client.get(f'/devices/{PI}/config', headers=user()).status_code == 401
    assert client.get(f'/devices/{PI}/config').status_code == 401
    assert client.get('/devices/esp32-1/config', headers=DEVICE).status_code == 404   # not a raspberry-pi
    assert client.get('/devices/nope/config', headers=DEVICE).status_code == 404


# ------------------------------------------------------------------------- per-device tokens

def test_device_token_works_on_own_device_routes(client):
    token = issue()
    h = bearer(token)
    assert client.post(f'/devices/{PI}/heartbeat', headers=h).status_code == 200
    cid = queue(client).json()['id']
    got = client.get(f'/devices/{PI}/commands', headers=h).json()['commands']
    assert [c['id'] for c in got] == [cid]
    assert client.post(f'/devices/{PI}/commands/{cid}/ack', headers=h, json={'result': 'done'}).status_code == 200
    rec = {'id': 'u-1', 'kind': 'flow', 'at': m.time.time(), 'lpm': 1.0}
    assert client.post(f'/devices/{PI}/telemetry/batch', headers=h, json={'records': [rec]}).json()['accepted'] == 1
    assert client.get(f'/devices/{PI}/config', headers=h).status_code == 200
    assert client.post('/telemetry', headers=h, json={'zone_id': 1, 'node_id': 'esp32-1', 'sensor_id': 's1', 'moisture': 40}).status_code == 201
    with db() as c:
        assert c.execute('SELECT last_used_at FROM device_tokens WHERE device_id=?', (PI,)).fetchone()[0] is not None


def test_device_token_is_bound_to_its_device(client):
    client.post('/devices', headers=DEVICE, json={'id': 'pi-2', 'kind': 'raspberry-pi', 'transport': 'wifi'})
    h = bearer(issue())
    cid = queue(client, headers=user()).json()['id']
    other = {'device_id': 'pi-2', 'type': 'stop_all', 'args': {}}
    assert client.post('/commands', headers=user(), json=other).status_code == 201
    assert client.post('/devices/pi-2/heartbeat', headers=h).status_code == 403
    assert client.get('/devices/pi-2/commands', headers=h).status_code == 403
    assert client.post(f'/devices/pi-2/commands/{cid}/ack', headers=h, json={'result': 'done'}).status_code == 403
    assert client.get('/devices/pi-2/config', headers=h).status_code == 403
    # Admin route stays shared-token only.
    assert client.post('/devices', headers=h, json={'id': 'pi-3', 'kind': 'raspberry-pi', 'transport': 'wifi'}).status_code == 401


def test_device_token_refused_on_app_routes(client):
    h = bearer(issue())
    assert client.get('/zones', headers=h).status_code == 401
    assert queue(client, headers=h).status_code == 401
    assert client.put('/zones/1/thresholds', headers=h, json={'low': 20, 'high': 60}).status_code == 401
    token = issue(rotate=True)
    with client.websocket_connect('/ws/live') as ws:
        ws.send_json({'token': token})
        with pytest.raises(m.WebSocketDisconnect):
            ws.receive_json()


def test_shared_token_still_works_everywhere(client):
    issue()
    assert client.post(f'/devices/{PI}/heartbeat', headers=DEVICE).status_code == 200
    assert client.get(f'/devices/{PI}/config', headers=DEVICE).status_code == 200
    assert client.get('/zones', headers=DEVICE).status_code == 200


def test_unknown_revoked_and_rotated_tokens(client):
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer('rdt_' + 'x' * 40)).status_code == 401
    old = issue()
    with pytest.raises(ValueError, match='already has an active token'):
        issue()
    new = issue(rotate=True)
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(old)).status_code == 401
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(new)).status_code == 200
    with db() as c:
        assert device_tokens.revoke(c, PI) is True
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(new)).status_code == 401
    third = issue()        # after a revoke a new token needs no --rotate
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(third)).status_code == 200
    with pytest.raises(ValueError, match='not registered'):
        issue('ghost-pi')


def test_only_the_hash_is_stored(client):
    token = issue()
    with db() as c:
        row = dict(c.execute('SELECT * FROM device_tokens').fetchone())
    assert row['token_hash'] == device_tokens.hash_token(token) and token not in str(row)
    for path in Path(m.DB).parent.glob('test.db*'):
        assert token.encode() not in path.read_bytes()


# ------------------------------------------------------------------------------- issuing tool

def test_tool_writes_token_to_file_only(client, tmp_path, capsys):
    out = tmp_path / 'rayyeport.token'
    issue_device_token.main(['--db', m.DB, 'issue', '--device', PI, '--out', str(out)])
    token = out.read_text(encoding='utf-8').strip()
    printed = capsys.readouterr()
    assert token.startswith('rdt_') and token not in printed.out + printed.err
    if os.name == 'posix':
        assert (out.stat().st_mode & 0o777) == 0o600
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(token)).status_code == 200
    # An existing file is never overwritten; a second token needs --rotate.
    with pytest.raises(SystemExit):
        issue_device_token.main(['--db', m.DB, 'issue', '--device', PI, '--out', str(out), '--rotate'])
    assert out.read_text(encoding='utf-8').strip() == token
    with pytest.raises(SystemExit):
        issue_device_token.main(['--db', m.DB, 'issue', '--device', PI, '--out', str(tmp_path / 'b.token')])
    assert not (tmp_path / 'b.token').exists()       # refused: no file left behind
    issue_device_token.main(['--db', m.DB, 'list'])
    listed = capsys.readouterr().out
    assert PI in listed and 'active' in listed and token not in listed
    issue_device_token.main(['--db', m.DB, 'revoke', '--device', PI])
    assert client.post(f'/devices/{PI}/heartbeat', headers=bearer(token)).status_code == 401


def test_tool_refuses_unknown_device(client, tmp_path):
    out = tmp_path / 'x.token'
    with pytest.raises(SystemExit):
        issue_device_token.main(['--db', m.DB, 'issue', '--device', 'ghost', '--out', str(out)])
    assert not out.exists()
