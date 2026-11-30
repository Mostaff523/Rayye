
import json

from edge.config import Config
from edge.api_client import APIClient


def main():

    print("RAYYE - AUTHENTICATION DIAGNOSTICS")

    if not Config.API_TOKEN:
        print("ERROR: API token not configured.")
        return

    client = APIClient()

    endpoints = [
        "/setup",
        "/devices",
        "/zones",
        "/status"
    ]

    for endpoint in endpoints:

        print(f"\n--- GET {endpoint} ---")

        result = client.request("GET", endpoint)

        print("HTTP:", result["status_code"])

        print(json.dumps(
            result["data"],
            indent=4
        ))

        if not result["success"]:
            print("Error:", result["error"])


if __name__ == "__main__":
    main()
