from fastapi.testclient import TestClient
from app import main as m

def test_health_and_readiness(tmp_path, monkeypatch):
    monkeypatch.setattr(m, 'DB', str(tmp_path / 'azure-test.db'))
    monkeypatch.setattr(m, 'TOKEN', 'test-token')
    with TestClient(m.app) as c:
        status = c.get('/health')
        assert status.status_code == 200
        assert status.json()['hardware'] == 'simulated'
        assert c.get('/ready').json() == {'status': 'ready'}
        assert c.get('/zones').status_code == 401
