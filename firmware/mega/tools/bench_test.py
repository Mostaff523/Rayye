"""Automated bench test for rayye_mega against docs/SERIAL_PROTOCOL.md (PROTO=2).

    pip install pyserial
    python tools/bench_test.py COM5          # Windows
    python3 tools/bench_test.py /dev/ttyACM0 # Raspberry Pi

Wire LEDs (5V -> 330 ohm -> LED -> pin, mimics active-LOW) or the relay board to D22-D28 first.
Watch the LEDs while it runs: each output lights with the master (D28), then goes off.
Takes about 17 s. Exit code 0 = all checks passed.
"""
import sys
import time

import serial  # pyserial

port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
s = serial.Serial(port, 115200, timeout=0.5)
n = 0
failures = 0


def readline(timeout=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        line = s.readline().decode(errors="replace").strip()
        if line:
            return line
    return ""


def cmd(text):
    """Send '<CMD> [args]' with a fresh id. Returns the reply without its id,
    e.g. 'ACK SV1=1' or 'NAK BADOUT'; '' on timeout. EVT lines are printed."""
    global n
    n += 1
    parts = text.split()
    cid = f"t{n}"
    s.write((" ".join([parts[0], cid, *parts[1:]]) + "\n").encode())
    while True:
        line = readline()
        if not line:
            return ""
        if line.startswith("EVT"):
            print(f"      (event: {line})")
            continue
        words = line.split()
        if words[:1] in (["ACK"], ["NAK"]) and words[1:2] == [cid]:
            return " ".join([words[0], *words[2:]])


def check(name, got, want):
    global failures
    ok = got == want or (want.endswith("*") and got.startswith(want[:-1]))
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:<34} {got}")


def status():
    return dict(kv.split("=", 1) for kv in cmd("STATUS").split()[1:] if "=" in kv)


print("Opening the port resets the Mega; waiting for EVT BOOT ...")
boot = readline(5.0)
check("boot event", boot, "EVT BOOT *")
s.write(b"\n")
check("version / protocol", cmd("VERSION"), "ACK FW=*")
if "PROTO=2" not in cmd("VERSION"):
    print("FAIL  Mega does not speak PROTO=2 - stop")
    sys.exit(1)
check("alloff", cmd("ALLOFF"), "ACK ALLOFF")

for out in ["SV1", "SV2", "SV3", "SV4", "P1", "P2"]:
    check(f"SET {out} 1", cmd(f"SET {out} 1"), f"ACK {out}=1")
    st = status()
    check(f"  {out} + MASTER on in STATUS", f"{st.get(out)}{st.get('MASTER')}", "11")
    time.sleep(0.5)
    check(f"SET {out} 0", cmd(f"SET {out} 0"), f"ACK {out}=0")

check("bad output", cmd("SET SV9 1"), "NAK BADOUT")
check("bad value", cmd("SET SV1 2"), "NAK BADVAL")
check("bad command", cmd("FOO"), "NAK BADCMD")

print("      safe shutdown: P1 LED goes OFF first, SV1 + master LEDs ~1 s later ...")
cmd("SET SV1 1")
cmd("SET P1 1")
check("ALLOFF", cmd("ALLOFF"), "ACK ALLOFF")
st = status()
check("  pump OFF, valve still ON", f"P1={st.get('P1')} SV1={st.get('SV1')}", "P1=0 SV1=1")
check("  STOPPING=1", st.get("STOPPING", ""), "1")
check("  SET refused while stopping", cmd("SET P1 1"), "NAK BUSY")
time.sleep(1.2)
st = status()
check("  valve + master OFF after 1 s", f"{st.get('SV1')}{st.get('MASTER')}{st.get('STOPPING')}", "000")

trips = int(status().get("TRIPS", "-1"))
check("SET SV1 1 before going silent", cmd("SET SV1 1"), "ACK SV1=1")
print("      going silent for 4 s - SV1 LED and master LED must go OFF ...")
check("watchdog event", readline(4.5), "EVT WATCHDOG ALLOFF")
st = status()
check("everything OFF after trip", f"{st.get('SV1')}{st.get('MASTER')}", "00")
check("TRIPS went up by one", st.get("TRIPS", ""), str(trips + 1))

cmd("ALLOFF")
print(f"\n{'ALL PASS' if failures == 0 else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
