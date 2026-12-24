
import re

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from edge.config import Config


def redact(text):
    """Error text that may go to the log: never the token. (requests puts the header value, so the
    token, into the message of an InvalidHeader error.)"""
    text = str(text)
    if Config.API_TOKEN:
        text = text.replace(Config.API_TOKEN, "***")
    return re.sub(r"(?i)bearer\s+[^\s'\"]+", "Bearer ***", text)


class APIClient:

    def __init__(self):
        self.base_url = Config.API_BASE_URL.rstrip("/")
        self.timeout = Config.REQUEST_TIMEOUT

        self.session = requests.Session()

        # Retry once if the server closed an idle connection just as we reused it.
        # Default Retry only repeats safe methods (GET/HEAD/...), never POST.
        retry = Retry(total=1, connect=1, read=1, status=0)
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.session.headers.update({
            "Accept": "application/json"
        })

        if Config.API_TOKEN:
            self.session.headers.update({
                "Authorization": f"Bearer {Config.API_TOKEN}"
            })

    def request(self, method, endpoint, **kwargs):

        url = f"{self.base_url}/{endpoint.lstrip('/')}"

        try:
            response = self.session.request(
                method,
                url,
                timeout=self.timeout,
                **kwargs
            )

            try:
                data = response.json()
            except ValueError:
                data = None

            return {
                "success": response.ok,
                "status_code": response.status_code,
                "data": data,
                "error": None if response.ok else response.reason
            }

        except requests.exceptions.Timeout:
            return {
                "success": False,
                "status_code": None,
                "data": None,
                "error": "Request timed out"
            }

        except requests.exceptions.RequestException as e:
            return {
                "success": False,
                "status_code": None,
                "data": None,
                "error": redact(e)
            }
    def send_heartbeat(self):
        return self.request("POST", f"/devices/{Config.DEVICE_ID}/heartbeat")

    def health_check(self):
        return self.request("GET", "/health")

    def readiness_check(self):
        return self.request("GET", "/ready")

    def get_devices(self):
        return self.request("GET", "/devices")

    def get_status(self):
        return self.request("GET", "/status")

    def get_zones(self):
        return self.request("GET", "/zones")

    # ---- cloud API v0.4 (docs/ARCHITECTURE.md). The two POSTs get no HTTP auto-retry beyond
    # the one-shot keep-alive retry above; the callers resend at application level instead.
    def get_commands(self):
        return self.request("GET", f"/devices/{Config.DEVICE_ID}/commands")

    def ack_command(self, command_id, result, detail=""):
        return self.request(
            "POST", f"/devices/{Config.DEVICE_ID}/commands/{command_id}/ack",
            json={"result": result, "detail": (detail or "")[:500]})

    def get_config(self):
        """Watering thresholds for this Pi (device route, alpha.6)."""
        return self.request("GET", f"/devices/{Config.DEVICE_ID}/config")

    def post_telemetry_batch(self, records):
        return self.request(
            "POST", f"/devices/{Config.DEVICE_ID}/telemetry/batch", json={"records": records})
