
import math
from datetime import datetime, timezone

from edge.api_client import APIClient
from edge.storage import Storage
from edge.config import Config


class SyncManager:

    def __init__(self, client=None, storage=None):

        self.client = (
            client if client is not None else APIClient()
        )

        self.storage = (
            storage if storage is not None else Storage()
        )

    def fetch(self, endpoint):

        result = self.client.request("GET", endpoint)

        if result["status_code"] != 200:
            raise RuntimeError(
                f"{endpoint}: HTTP {result['status_code']}"
            )

        return result["data"]

    @staticmethod
    def validate_setup(data):

        if not isinstance(data, dict):
            raise ValueError("Invalid setup response")

        setup = dict(data)

        for key in (
            "pump_capacity_zones",
            "active_sampling_seconds",
            "normal_sampling_seconds"
        ):
            setup[key] = int(setup[key])

            if setup[key] <= 0:
                raise ValueError(f"Invalid {key}")

        for key in (
            "area_m2",
            "low_water_level_pct"
        ):
            setup[key] = float(setup[key])

            if not math.isfinite(setup[key]):
                raise ValueError(f"Invalid {key}")

        if setup["area_m2"] <= 0:
            raise ValueError("Invalid irrigation area")

        if not 0 <= setup["low_water_level_pct"] <= 100:
            raise ValueError("Invalid water threshold")

        if setup["pump_capacity_zones"] not in (1, 2):
            raise ValueError("Invalid pump capacity")

        if not isinstance(setup.get("location"), str):
            raise ValueError("Invalid location")

        return setup

    @staticmethod
    def validate_records(data, key):

        if isinstance(data, dict):
            data = data.get(key)

        if not isinstance(data, list):
            raise ValueError(f"Invalid {key} response")

        ids = set()

        for item in data:

            if not isinstance(item, dict) or "id" not in item:
                raise ValueError(f"Invalid {key} record")

            record_id = item["id"]

            if key == "devices":
                if not isinstance(record_id, str) or not record_id:
                    raise ValueError("Invalid device ID")

            elif key == "zones":
                if type(record_id) is not int or record_id <= 0:
                    raise ValueError("Invalid zone ID")

            if record_id in ids:
                raise ValueError(f"Duplicate ID in {key}")

            ids.add(record_id)

        return data

    def get_cached_config(self):

        return self.storage.get_setting(
            "cloud_configuration", None
        )

    def sync_configuration(self):

        try:

            setup = self.validate_setup(
                self.fetch("/setup")
            )

            devices = self.validate_records(
                self.fetch("/devices"), "devices"
            )

            zones = self.validate_records(
                self.fetch("/zones"), "zones"
            )

        except (
            RuntimeError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError
        ) as error:

            message = str(error)

            self.storage.log_event(
                "warning",
                f"Configuration sync failed: {message}"
            )

            return {
                "success": False,
                "error": message,
                "cached": self.get_cached_config() is not None
            }

        snapshot = {
            "device_id": Config.DEVICE_ID,
            "synced_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "setup": setup,
            "devices": devices,
            "zones": zones
        }

        self.storage.set_setting(
            "cloud_configuration",
            snapshot
        )

        self.storage.log_event(
            "info",
            "Cloud configuration synchronized"
        )

        return {
            "success": True,
            "device_count": len(devices),
            "zone_count": len(zones),
            "synced_at": snapshot["synced_at"]
        }
