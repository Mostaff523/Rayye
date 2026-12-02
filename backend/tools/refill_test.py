"""End-to-end refill_tank test against alpha through a tunnel on 127.0.0.1:8001.
Needs edge running with --cloud and a fresh ID token (get_firebase_id_token.py).
SIMULATION ONLY: if the water tank is >= 90 % it first queues a 15 s water_zone (zone 1) to make room,
then queues a 60 s refill_tank and follows ACK, outputs and water level.
"""
import json, os, sys, time, urllib.request, urllib.error
from pathlib import Path
TOK = (Path(os.environ["USERPROFILE"]) / ".rayye" / "firebase_id_token").read_text().strip()

def call(path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8001" + path, data=json.dumps(body).encode() if body else None,
        method="POST" if body else "GET", headers={"Content-Type": "application/json", "Authorization": "Bearer " + TOK})
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            sys.exit("HTTP %s %s" % (e.code, e.read().decode()[:300]))
        except OSError:
            if body or attempt == 3:
                raise
            time.sleep(1)

def on():
    return [a["id"] for a in call("/actuators") if a["state"] == "on"]

def tank():
    return next(w["level_pct"] for w in call("/dashboard")["water_levels"] if w["sensor_id"] == "tank-water")

def now():
    return time.strftime("%H:%M:%S")

def queue(typ, args):
    c = call("/commands", {"device_id": "rayyeport", "type": typ, "args": args, "ttl_s": 120})
    print(now(), "queued command", c["id"], typ, args, flush=True)
    return c["id"]

def follow(cid, seconds, stop_when):
    last, t0 = None, time.time()
    while time.time() - t0 < seconds:
        c, o, lv = call("/commands/%d" % cid), on(), tank()
        view = (c["status"], c.get("result_detail"), o, lv)
        if view != last:
            print(now(), "status=%s detail=%r on=%s water=%s%%" % view, flush=True)
            last = view
        if c["status"] in ("rejected", "failed", "expired") or stop_when(c, o, lv, time.time() - t0):
            return c
        time.sleep(2)
    return call("/commands/%d" % cid)

if tank() >= 90:
    w = queue("water_zone", {"zone_id": 1, "duration_s": 15, "source": "water"})
    c = follow(w, 120, lambda c, o, lv, t: c["status"] == "done" and not o and lv < 90 and t > 25)
    if c["status"] != "done" or tank() >= 90 or on():
        sys.exit("no room for a refill (status %s, water %s, on %s)" % (c["status"], tank(), on()))
r = queue("refill_tank", {"duration_s": 60})
seen = []
follow(r, 110, lambda c, o, lv, t: (seen.append(1) if "P2" in o else None) or (c["status"] == "done" and not o and t > (20 if seen else 80)))
print(now(), "final: on=%s water=%s%%" % (on(), tank()))
