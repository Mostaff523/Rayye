"""Water tank refill levels: the app reads and writes them, the Pi gets them in GET /devices/{id}/config."""
import pytest

from app import main as m
from test_v040_alpha6 import bearer, issue
from test_v040_control import DEVICE, PI, client, user  # noqa: F401  (client = fixture)

URL = f'/devices/{PI}/refill-levels'
GOOD = {'start_pct': 25, 'stop_pct': 85}


def config(client):
    return client.get(f'/devices/{PI}/config', headers=DEVICE).json()


def test_defaults_until_saved(client):
    assert client.get(URL, headers=user()).json() == {
        'device_id': PI, 'start_pct': 20, 'stop_pct': 80, 'updated_at': None, 'updated_by': None}
    assert config(client)['refill'] == {'start_pct': 20, 'stop_pct': 80, 'updated_at': None}


def test_save_records_who_and_reaches_the_pi_config(client):
    before = config(client)
    r = client.put(URL, headers=user(), json=GOOD)
    assert r.status_code == 200
    body = r.json()
    assert (body['start_pct'], body['stop_pct'], body['updated_by']) == (25, 85, 'firebase:uid-ok')
    assert body['updated_at'] is not None and client.get(URL, headers=user()).json() == body
    after = config(client)
    assert after['refill'] == {'start_pct': 25, 'stop_pct': 85, 'updated_at': body['updated_at']}
    assert after['version'] != before['version'] and after['zones'] == before['zones']
    assert config(client)['version'] == after['version']             # stable while nothing changes
    event = client.get('/events', headers=user()).json()[0]
    assert event['action'] == 'config'
    assert event['reason'] == f'{PI} refill levels 20/80 -> 25/85 by firebase:uid-ok'


@pytest.mark.parametrize('start,stop', [(15, 40), (50, 95), (15, 95), (20, 40), (50, 70)])
def test_limits_are_accepted(client, start, stop):
    assert client.put(URL, headers=user(), json={'start_pct': start, 'stop_pct': stop}).status_code == 200


@pytest.mark.parametrize('body', [
    {'start_pct': 14.9, 'stop_pct': 80},
    {'start_pct': 50.1, 'stop_pct': 80},
    {'start_pct': 15, 'stop_pct': 39.9},
    {'start_pct': 20, 'stop_pct': 95.1},
    {'start_pct': 40, 'stop_pct': 59.9},      # gap < 20 points
    {'start_pct': 20},
    {'start_pct': None, 'stop_pct': 80},
    {'start_pct': 'x', 'stop_pct': 80},
    {'start_pct': 20, 'stop_pct': 80, 'max_run_s': 900},
])
def test_bad_values_change_nothing(client, body):
    client.put(URL, headers=user(), json=GOOD)
    assert client.put(URL, headers=user(), json=body).status_code == 422
    assert config(client)['refill']['start_pct'] == 25 and config(client)['refill']['stop_pct'] == 85


def test_saving_switches_nothing(client):
    states = client.get('/actuators', headers=user()).json()
    client.put(URL, headers=user(), json={'start_pct': 50, 'stop_pct': 95})
    assert client.get('/commands', headers=user()).json() == []
    assert client.get('/actuators', headers=user()).json() == states


def test_app_auth_and_known_pi_only(client):
    for headers, code in [({}, 401), (user(uid='stranger'), 403), (bearer(issue()), 401)]:
        assert client.get(URL, headers=headers).status_code == code
        assert client.put(URL, headers=headers, json=GOOD).status_code == code
    for device in ('nope', 'esp32-1'):
        assert client.get(f'/devices/{device}/refill-levels', headers=user()).status_code == 404
        assert client.put(f'/devices/{device}/refill-levels', headers=user(), json=GOOD).status_code == 404
    assert config(client)['refill']['updated_at'] is None


def test_kept_after_a_backend_restart(client):
    client.put(URL, headers=user(), json=GOOD)
    m.init()
    assert client.get(URL, headers=user()).json()['start_pct'] == 25
