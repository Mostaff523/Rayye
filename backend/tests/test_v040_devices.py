"""v0.4.0 device registration: Raspberry Pi edge controller and BLE ESP32 nodes."""
import pytest
from fastapi.testclient import TestClient
from app import main as m


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(m, 'DB', str(tmp_path / 'test.db'))
    monkeypatch.setattr(m, 'TOKEN', 'test-token')
    m.ACTIVE.clear()
    with TestClient(m.app) as c:
        c.headers['Authorization'] = 'Bearer test-token'
        yield c
    m.ACTIVE.clear()


def device(c, id):
    return next(d for d in c.get('/devices').json() if d['id'] == id)


def test_health_reports_version(client):
    body = client.get('/health').json()
    assert body['version'] == m.API_VERSION == client.get('/openapi.json').json()['info']['version']
    assert body['hardware'] == 'simulated'


def test_register_pi_and_heartbeat_advances_last_seen(client, monkeypatch):
    r = client.post('/devices', json={'id': 'pi-1', 'kind': 'raspberry-pi', 'transport': 'wifi'})
    assert r.status_code == 201
    assert device(client, 'pi-1')['last_seen'] is None
    monkeypatch.setattr(m.time, 'time', lambda: 1000.0)
    assert client.post('/devices/pi-1/heartbeat').status_code == 200
    first = device(client, 'pi-1')['last_seen']
    monkeypatch.setattr(m.time, 'time', lambda: 1030.0)
    client.post('/devices/pi-1/heartbeat')
    assert first == 1000.0 and device(client, 'pi-1')['last_seen'] == 1030.0


def test_register_ble_esp32(client):
    r = client.post('/devices', json={'id': 'esp32-ble-1', 'kind': 'esp32', 'transport': 'ble'})
    assert r.status_code == 201
    assert device(client, 'esp32-ble-1')['transport'] == 'ble'


@pytest.mark.parametrize('kind,transport', [
    ('arduino-mega', 'ble'),
    ('arduino-mega', 'wifi'),
    ('raspberry-pi', 'usb-serial'),
    ('raspberry-pi', 'ble'),
    ('esp32', 'usb-serial'),
])
def test_rejects_invalid_kind_transport_pairs(client, kind, transport):
    r = client.post('/devices', json={'id': 'bad', 'kind': kind, 'transport': transport})
    assert r.status_code == 422
    assert not [d for d in client.get('/devices').json() if d['id'] == 'bad']


def test_rejects_unknown_kind(client):
    assert client.post('/devices', json={'id': 'x', 'kind': 'toaster', 'transport': 'wifi'}).status_code == 422


def test_device_endpoints_require_token(client):
    client.post('/devices', json={'id': 'pi-1', 'kind': 'raspberry-pi', 'transport': 'wifi'})
    client.headers.pop('Authorization')
    assert client.post('/devices', json={'id': 'pi-2', 'kind': 'raspberry-pi', 'transport': 'wifi'}).status_code == 401
    assert client.post('/devices/pi-1/heartbeat').status_code == 401


def test_heartbeat_unknown_device_is_404(client):
    assert client.post('/devices/nope/heartbeat').status_code == 404
