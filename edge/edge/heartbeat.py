
import time
from datetime import datetime, timezone

from edge.config import Config
from edge.api_client import APIClient
from edge.storage import Storage


class HeartbeatManager:

    def __init__(self, client=None, storage=None):

        self.client = client if client is not None else APIClient()
        self.storage = storage if storage is not None else Storage()

        self.interval = Config.HEARTBEAT_INTERVAL

        self.online = self.storage.get_setting(
            "cloud_online", None
        )

    def check(self):

        result = self.client.health_check()

        data = result.get("data")

        server_ok = (
            result["success"]
            and isinstance(data, dict)
            and data.get("status") == "ok"
        )

        if server_ok:
            # Server is up: report this Pi as alive so last_seen updates.
            result = self.client.send_heartbeat()

        current_status = server_ok and result["success"]

        status_code = result["status_code"]

        self.storage.save_heartbeat(
            current_status,
            status_code
        )

        if self.online != current_status:

            if current_status:
                self.storage.log_event(
                    "info",
                    "Cloud connection established"
                )

            else:
                self.storage.log_event(
                    "warning",
                    f"Cloud unavailable: {result['error'] or status_code}"
                )

        self.online = current_status

        self.storage.set_setting(
            "cloud_online", self.online
        )

        return {
            "timestamp": datetime.now(
                timezone.utc
            ).isoformat(),
            "device_id": Config.DEVICE_ID,
            "online": self.online,
            "status_code": status_code,
            "error": result["error"]
        }

    def run(self):

        print("Rayye heartbeat manager started.")
        print(f"Interval: {self.interval} seconds")

        try:

            while True:

                result = self.check()

                status = (
                    "ONLINE"
                    if result["online"]
                    else "UNAVAILABLE"
                )

                print(
                    f"[{result['timestamp']}] "
                    f"{status} | "
                    f"HTTP {result['status_code']}",
                    flush=True
                )

                time.sleep(self.interval)

        except KeyboardInterrupt:

            print("\nHeartbeat manager stopped.")
