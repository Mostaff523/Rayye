#!/usr/bin/env python3
"""Rayye Mega bench console.

Sends PING every second (keeps the Mega's link watchdog fed) and lets you type
commands without IDs; the script adds them. Ctrl+C to quit.

    pip install pyserial
    python bench.py COM5            # Windows
    python3 bench.py /dev/ttyACM0   # Raspberry Pi

Type e.g.:  SET SV1 1   SET P1 0   ALLOFF   STATUS   VERSION
Type  pause  to stop pinging (the Mega should go ALL OFF after 3 s),
and  resume  to start again.
"""
import sys
import threading
import time

import serial  # pyserial

port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
ser = serial.Serial(port, 115200, timeout=0.2)
lock = threading.Lock()
counter = 0
pinging = True


def send(cmd: str) -> None:
    global counter
    with lock:
        counter += 1
        parts = cmd.split()
        line = " ".join([parts[0], f"b{counter}", *parts[1:]])
        ser.write((line + "\n").encode())
        if parts[0].upper() != "PING":
            print(f">> {line}")


def reader() -> None:
    while True:
        line = ser.readline().decode(errors="replace").strip()
        if line and not line.endswith(" PONG"):
            print(f"<< {line}")


def pinger() -> None:
    while True:
        if pinging:
            send("PING")
        time.sleep(1.0)


print(f"Opening {port}; the Mega resets on open, waiting for EVT BOOT...")
time.sleep(2.5)
threading.Thread(target=reader, daemon=True).start()
threading.Thread(target=pinger, daemon=True).start()
try:
    while True:
        cmd = input().strip()
        if not cmd:
            continue
        if cmd.lower() == "pause":
            pinging = False
            print("-- pinging paused; expect EVT WATCHDOG ALLOFF in ~3 s")
        elif cmd.lower() == "resume":
            pinging = True
            print("-- pinging resumed")
        else:
            send(cmd)
except (KeyboardInterrupt, EOFError):
    send("ALLOFF")
    time.sleep(0.3)
