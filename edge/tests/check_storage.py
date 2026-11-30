
from edge.storage import Storage
from edge.config import Config
from pathlib import Path
from tempfile import TemporaryDirectory
import json


def main():

    print("=" * 45)
    print("RAYYE - STORAGE DIAGNOSTICS")
    print("=" * 45)

    with TemporaryDirectory() as folder:

        path = Path(folder) / "test.db"
        storage = Storage(path)

        print("\nDatabase initialized successfully.")

        record_id = storage.save_telemetry(
            Config.DEVICE_ID,
            {
                "temperature": 25.4,
                "humidity": 61.0,
                "soil_moisture": 42.0
            },
            simulated=True
        )

        print("\nSimulated telemetry saved.")

        storage.log_event(
            "info", "Storage diagnostic test"
        )

        storage.save_heartbeat(True, 200)

        storage.set_setting(
            "simulation_mode", True
        )

        pending = storage.get_pending_telemetry()

        print("\nPending telemetry:")
        print(json.dumps(pending, indent=4))

        assert len(pending) == 1
        assert pending[0]["id"] == record_id
        assert pending[0]["simulated"] == 1

        storage.mark_synced(record_id)

        remaining = storage.get_pending_telemetry()

        print("\nPending after synchronization test:")
        print(remaining)

        assert remaining == []

        assert storage.get_setting(
            "simulation_mode"
        ) is True

        print("\nAll storage tests passed.")


if __name__ == "__main__":
    main()
