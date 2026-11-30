
from pathlib import Path
from tempfile import TemporaryDirectory

from edge.storage import Storage
from edge.sync import SyncManager


class MockAPIClient:

    def __init__(self):
        self.online = True
        self.invalid = False

    def request(self, method, endpoint):

        assert method == "GET"

        if not self.online:
            return {
                "success": False,
                "status_code": 502,
                "data": None,
                "error": "Bad Gateway"
            }

        responses = {
            "/setup": {
                "pump_capacity_zones": "2",
                "location": "Port Said, Egypt",
                "area_m2": "2",
                "low_water_level_pct": "15",
                "active_sampling_seconds": "10",
                "normal_sampling_seconds": "900"
            },
            "/devices": [
                {"id": "mega-1"},
                {"id": "esp32-1"},
                {"id": "esp32-2"}
            ],
            "/zones": [
                {"id": 1, "name": "Zone 1"},
                {"id": 2, "name": "Zone 2"}
            ]
        }

        if self.invalid:
            responses["/setup"]["area_m2"] = "-1"

        return {
            "success": True,
            "status_code": 200,
            "data": responses[endpoint],
            "error": None
        }


def main():

    print("RAYYE - SYNCHRONIZATION DIAGNOSTICS")

    with TemporaryDirectory() as folder:

        storage = Storage(
            Path(folder) / "test.db"
        )

        client = MockAPIClient()
        sync = SyncManager(client, storage)

        print("\nTest 1: Successful synchronization")

        result = sync.sync_configuration()

        assert result["success"]
        assert result["device_count"] == 3
        assert result["zone_count"] == 2

        print("PASSED")

        print("\nTest 2: Configuration type conversion")

        cached = sync.get_cached_config()

        assert cached["setup"]["area_m2"] == 2.0
        assert cached["setup"]["low_water_level_pct"] == 15.0

        assert isinstance(
            cached["setup"]["normal_sampling_seconds"],
            int
        )

        print("PASSED")

        print("\nTest 3: Cloud outage")

        client.online = False

        assert not sync.sync_configuration()["success"]
        assert sync.get_cached_config() == cached

        print("PASSED")

        print("\nTest 4: Invalid cloud configuration")

        client.online = True
        client.invalid = True

        assert not sync.sync_configuration()["success"]
        assert sync.get_cached_config() == cached

        print("PASSED")

        print("\nTest 5: Persistent cache")

        sync = SyncManager(
            client, Storage(storage.db_path)
        )

        assert sync.get_cached_config() == cached

        print("PASSED")

        print("\nTest 6: Cloud recovery")

        client.invalid = False

        assert sync.sync_configuration()["success"]

        print("PASSED")

        print("\nAll synchronization tests passed.")


if __name__ == "__main__":
    main()
