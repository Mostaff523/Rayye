
from edge.heartbeat import HeartbeatManager
from edge.storage import Storage
from pathlib import Path
from tempfile import TemporaryDirectory


class MockAPIClient:

    def send_heartbeat(self):
        # Mirrors the real client: succeeds when the fake cloud is online.
        return self.health_check()

    def __init__(self):
        self.online = True

    def health_check(self):

        if self.online:
            return {
                "success": True,
                "status_code": 200,
                "data": {"status": "ok"},
                "error": None
            }

        return {
            "success": False,
            "status_code": 502,
            "data": None,
            "error": "Bad Gateway"
        }


def main():

    print("RAYYE - HEARTBEAT DIAGNOSTICS")

    with TemporaryDirectory() as folder:

        storage = Storage(
            Path(folder) / "test.db"
        )

        client = MockAPIClient()

        manager = HeartbeatManager(
            client=client,
            storage=storage
        )

        print("\nTest 1: Cloud available")
        assert manager.check()["online"] is True
        print("PASSED")

        print("\nTest 2: Cloud failure")
        client.online = False
        assert manager.check()["online"] is False
        print("PASSED")

        print("\nTest 3: Persistent failure")
        assert manager.check()["online"] is False
        print("PASSED")

        print("\nTest 4: Cloud recovery")
        client.online = True
        assert manager.check()["online"] is True
        print("PASSED")

        print("\nTest 5: Database records")

        with storage.connect() as db:

            heartbeats = db.execute(
                "SELECT COUNT(*) FROM heartbeat"
            ).fetchone()[0]

            events = db.execute(
                "SELECT COUNT(*) FROM events"
            ).fetchone()[0]

        assert heartbeats == 4
        assert events == 3

        assert storage.get_setting(
            "cloud_online"
        ) is True

        print("PASSED")

        print("\nAll heartbeat tests passed.")


if __name__ == "__main__":
    main()
