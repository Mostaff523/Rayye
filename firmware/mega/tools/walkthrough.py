"""Slow, timed walkthrough of the pumps-first shutdown and link watchdog on a real Mega."""
import sys, time
import serial

s = serial.Serial(sys.argv[1], 115200, timeout=0.05)
t0 = time.monotonic()
n = 0

def ts():
    return f"{time.monotonic() - t0:7.3f}s"

def readline(timeout):
    end = time.monotonic() + timeout
    buf = b""
    while time.monotonic() < end:
        buf += s.readline()
        if buf.endswith(b"\n"):
            return buf.decode(errors="replace").strip()
    return buf.decode(errors="replace").strip()

def cmd(text, quiet=False):
    global n
    n += 1
    p = text.split(); cid = f"w{n}"
    s.write((" ".join([p[0], cid, *p[1:]]) + "\n").encode())
    while True:
        line = readline(1.0)
        if not line:
            return ""
        if line.startswith("EVT"):
            print(f"{ts()}  << {line}")
            continue
        w = line.split()
        if w[1:2] == [cid]:
            if not quiet:
                print(f"{ts()}  {text:<12} -> {line}")
            return line

KEYS = ("SV1", "SV2", "SV3", "SV4", "P1", "P2", "MASTER", "STOPPING", "TRIPS")
bad_replies = []

def status():
    for _ in range(5):
        r = cmd("STATUS", quiet=True)
        st = dict(kv.split("=", 1) for kv in r.split()[2:] if "=" in kv)
        if all(k in st for k in KEYS):
            return st
        bad_replies.append(r)
        print(f"{ts()}  !! incomplete STATUS reply: {r!r}")
        if not r:
            print("!! Mega not answering - stopping"); sys.exit(2)
    sys.exit(2)

def hold(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        cmd("PING", quiet=True); time.sleep(0.5)

def outs(st):
    return " ".join(f"{k}={st[k]}" for k in ("SV1", "SV2", "SV3", "SV4", "P1", "P2", "MASTER", "STOPPING"))

print("Waiting for boot ...")
while "EVT BOOT" not in (l := readline(5)):
    if not l: break
print(f"{ts()}  << {l}")
cmd("ALLOFF"); time.sleep(1.2)

print("\n=== TEST A: pumps-first shutdown ===")
for o in ("SV2", "SV3", "P1"):
    cmd(f"SET {o} 1")
print(f"{ts()}  state: {outs(status())}   (holding 4 s - SV2, SV3, P1 relays ON)")
hold(4)
r = cmd("ALLOFF"); t_all = time.monotonic()
print(f"{ts()}  SET P1 1 during stop -> {cmd('SET P1 1', quiet=True)}")
pump_off = valve_off = None
last = None
while time.monotonic() - t_all < 2.5:
    st = status(); dt = time.monotonic() - t_all
    if pump_off is None and st["P1"] == "0": pump_off = dt
    if valve_off is None and st["SV2"] == "0" and st["SV3"] == "0": valve_off = dt
    if outs(st) != last:
        print(f"{ts()}  +{dt*1000:5.0f} ms  {outs(st)}"); last = outs(st)
    time.sleep(0.05)
print(f"RESULT A: pump off at +{pump_off*1000:.0f} ms, valves off at +{valve_off*1000:.0f} ms "
      f"-> gap {1000*(valve_off-pump_off):.0f} ms (want ~1000)")
time.sleep(2)

print("\n=== TEST B: link watchdog ===")
for o in ("SV1", "SV4", "P2"):
    cmd(f"SET {o} 1")
print(f"{ts()}  state: {outs(status())}   (holding 3 s with PINGs - SV1, SV4, P2 relays ON)")
hold(3)
print(f"{ts()}  going SILENT now (Pi 'crashed') ...")
t_sil = time.monotonic()
evt = ""
while time.monotonic() - t_sil < 6:
    l = readline(0.2)
    if l.startswith("EVT"):
        evt = l; t_evt = time.monotonic(); print(f"{ts()}  << {l}"); break
if not evt:
    print("RESULT B: FAIL - no watchdog event within 6 s"); sys.exit(1)
# The link is dead from the Mega's view: it already shut down; polling STATUS now is fine.
pump_off = valve_off = None; last = None
while time.monotonic() - t_evt < 2.5:
    st = status(); dt = time.monotonic() - t_evt
    if pump_off is None and st["P2"] == "0": pump_off = dt
    if valve_off is None and st["SV1"] == "0" and st["SV4"] == "0": valve_off = dt
    if outs(st) != last:
        print(f"{ts()}  +{dt*1000:5.0f} ms  {outs(st)}"); last = outs(st)
    time.sleep(0.05)
st = status()
print(f"RESULT B: watchdog tripped {1000*(t_evt-t_sil):.0f} ms after last command (want ~3000); "
      f"P2 off by +{pump_off*1000:.0f} ms, valves off at +{valve_off*1000:.0f} ms after the event; TRIPS={st['TRIPS']}")
cmd("ALLOFF")
print(f"incomplete STATUS replies: {len(bad_replies)}")
s.close()
