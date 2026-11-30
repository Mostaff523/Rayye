
from edge.api_client import APIClient
from edge.config import Config
import json


def main():

    client = APIClient()

    print("=" * 45)
    print("RAYYE - API DIAGNOSTICS")
    print("=" * 45)

    print(f"Device: {Config.DEVICE_ID}")
    print(f"Backend: {Config.API_BASE_URL}")
    print(f"Simulation: {Config.SIMULATION_MODE}")
    print(f"Token configured: {bool(Config.API_TOKEN)}")

    print("\n--- Health Check ---")
    print(json.dumps(client.health_check(), indent=4))

    print("\n--- Readiness Check ---")
    print(json.dumps(client.readiness_check(), indent=4))

    print("\nDiagnostics completed.")


if __name__ == "__main__":
    main()
