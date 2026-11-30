"""Bench test for rayye_mega. Usage: python bench_test.py /dev/ttyACM0   (pip install pyserial)
Wire LEDs (with ~330 ohm resistors) or the relay board to D22-D28 before running."""
import sys, time, serial

port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
s = serial.Serial(port, 115200, timeout=1)
n = 0

def send(cmd, expect=None):
    s.write((cmd + "\n").encode())
    resp = s.readline().decode().strip()
    ok = expect is None or resp.startswith(expect)
    print(f"{'PASS' if ok else 'FAIL'}  {cmd:<22} -> {resp}")
    return resp

def cid():
    global n; n += 1; return str(n)

print("waiting for boot:", s.readline().decode().strip() or "(no EVT BOOT - already running?)")
time.sleep(0.5); s.reset_input_buffer()

send(f"SET {cid()} SV1 1", "NAK")           # refused: not armed yet
s.write(b"PING\n"); print("arm:", s.readline().decode().strip(), "/", s.readline().decode().strip())
for out in ["SV1", "SV2", "SV3", "SV4", "P1", "P2"]:
    send(f"SET {cid()} {out} 1", "ACK"); time.sleep(0.7); send("PING", "PONG")
    send(f"SET {cid()} {out} 0", "ACK")
send(f"SET {cid()} SV9 1", "NAK"); send(f"SET {cid()} SV1 2", "NAK"); send(f"FOO {cid()}", "NAK")
send(f"SET {cid()} SV1 1", "ACK"); send(f"STATUS {cid()}", "STATE")
print("going silent for 4 s - SV1 LED and master must go OFF ...")
time.sleep(4)
print("event:", s.readline().decode().strip(), "(expect EVT WATCHDOG)")
send(f"STATUS {cid()}", "STATE")
