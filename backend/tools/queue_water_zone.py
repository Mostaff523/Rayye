"""Queue ONE water_zone (zone 1, water, 60 s) for rayyeport on alpha via the laptop tunnel.
Reads the Firebase ID token from a file; prints only status + command id."""
import json, os, sys, urllib.request, urllib.error
from pathlib import Path

BASE = os.environ.get("ALPHA_URL", "http://127.0.0.1:8001")
tok = (Path(os.environ["USERPROFILE"]) / ".rayye" / "firebase_id_token").read_text().strip()
body = json.dumps({"device_id": "rayyeport", "type": "water_zone",
                   "args": {"zone_id": 1, "duration_s": 60, "source": "water"}, "ttl_s": 300}).encode()
req = urllib.request.Request(BASE + "/commands", data=body, method="POST",
                             headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    print("queued:", {k: d.get(k) for k in ("id", "type", "status", "args", "expires_at")})
except urllib.error.HTTPError as e:
    print("HTTP", e.code, e.read().decode()[:300]); sys.exit(1)
