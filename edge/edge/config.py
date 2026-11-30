import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


class Config:
    DEVICE_ID = os.getenv("DEVICE_ID", "rayyeport")
    API_BASE_URL = os.getenv("API_BASE_URL", "")
    API_TOKEN = os.getenv("API_TOKEN", "")

    HEARTBEAT_INTERVAL = int(
        os.getenv("HEARTBEAT_INTERVAL", "30")
    )

    REQUEST_TIMEOUT = int(
        os.getenv("REQUEST_TIMEOUT", "10")
    )

    SIMULATION_MODE = (
        os.getenv("SIMULATION_MODE", "true").lower()
        == "true"
    )
