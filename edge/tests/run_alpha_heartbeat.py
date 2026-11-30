"""Send real heartbeats to the server set in API_BASE_URL. For the alpha test only."""
import time
from pathlib import Path

from edge.api_client import APIClient
from edge.config import Config
from edge.heartbeat import HeartbeatManager
from edge.storage import Storage


def main(count=3, interval=5):
    if "127.0.0.1" not in Config.API_BASE_URL:
        raise SystemExit(f"Refusing to run: API_BASE_URL is {Config.API_BASE_URL}, not the tunnel.")
    print(f"Target: {Config.API_BASE_URL}  device: {Config.DEVICE_ID}")
    db = Path(__file__).resolve().parent.parent / "data" / "alpha-test.db"
    manager = HeartbeatManager(client=APIClient(), storage=Storage(db))
    for i in range(count):
        result = manager.check()
        print(f"{i + 1}: online={result['online']}  HTTP {result['status_code']}", flush=True)
        if i < count - 1:
            time.sleep(interval)


if __name__ == "__main__":
    main()
