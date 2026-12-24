"""Queue ONE command for rayyeport on alpha (via the laptop tunnel) and wait for its ACK.

Reads the Firebase ID token from %USERPROFILE%\\.rayye\\firebase_id_token (override: --token-file);
never prints it. Prints the command id, then the final status / result / detail.

Examples:
  python backend/tools/queue_command.py set_actuator --actuator SV1 --state on --duration 60
  python backend/tools/queue_command.py set_actuator --actuator SV2 --state on --duration 30
  python backend/tools/queue_command.py reset_lockout
  python backend/tools/queue_command.py stop_all
  python backend/tools/queue_command.py water_zone --zone 1 --duration 60 --source water
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("ALPHA_URL", "http://127.0.0.1:8001")
DEFAULT_TOKEN = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".rayye" / "firebase_id_token"
FINAL = {"done", "rejected", "failed", "expired", "cancelled"}


def call(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("type", choices=("water_zone", "stop_all", "set_actuator", "reset_lockout"))
    ap.add_argument("--device", default="rayyeport")
    ap.add_argument("--actuator", help="set_actuator: SV1-SV4, P2 (the Pi refuses P1)")
    ap.add_argument("--state", choices=("on", "off"), help="set_actuator")
    ap.add_argument("--duration", type=int, help="seconds (set_actuator when on, water_zone)")
    ap.add_argument("--zone", type=int, default=1, help="water_zone")
    ap.add_argument("--source", default="water", choices=("water", "fert"), help="water_zone")
    ap.add_argument("--ttl", type=int, default=120, help="command TTL in s (10-600)")
    ap.add_argument("--wait", type=int, default=30, help="seconds to wait for the ACK (0 = don't wait)")
    ap.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN)
    a = ap.parse_args()

    args = {}
    if a.type == "set_actuator":
        if not (a.actuator and a.state):
            ap.error("set_actuator needs --actuator and --state")
        args = {"actuator": a.actuator, "on": a.state == "on"}
        if a.duration is not None:
            args["duration_s"] = a.duration
    elif a.type == "water_zone":
        args = {"zone_id": a.zone, "duration_s": a.duration or 60, "source": a.source}

    token = a.token_file.read_text().strip()
    try:
        cmd = call("POST", "/commands", token,
                   {"device_id": a.device, "type": a.type, "args": args, "ttl_s": a.ttl})
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read().decode()[:300])
        return 1
    print("queued:", cmd.get("id"), a.type, args)
    deadline = time.time() + a.wait
    while a.wait and time.time() < deadline:
        time.sleep(1.5)
        cmd = call("GET", f"/commands/{cmd['id']}", token)
        if cmd.get("status") in FINAL:
            break
    print("final:", {k: cmd.get(k) for k in ("status", "result_detail")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
