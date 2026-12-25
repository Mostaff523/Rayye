"""Type sensor values by hand and switch the REAL Mega relays with the real controller logic.

For a DRY bench test only: pump power disconnected, the no-flow (dry-pump) check is OFF.
Stop the service first, then run from the folder that holds edge/:
    sudo systemctl stop rayye-edge
    .venv/bin/python -m edge.manual_real
No sensors, database file or cloud is used. Time is real. Quit switches everything off.
"""

import argparse
import glob
import logging
import math
import queue
import signal
import subprocess
import sys
import threading
from concurrent.futures import Future
from dataclasses import replace

from edge.soil_sim import MemoryStorage          # first: it blanks the cloud settings
from edge import ble_protocol as bp
from edge.ble_config import BleConfig, TankCal
from edge.ble_sensors import install
from edge.main import Controller, Settings
from edge.manual_sim import SOIL, TANKS, names
from edge.mega_link import OUTPUTS, MegaLink, RealClock, SerialTransport

HELP = """
  z1 25          zone 1 soil at 25 % (both sensors); z2 for zone 2
  SM1A 25        one soil sensor only
  water 10       water tank at 10 %;  fert 10  for the fertigation tank
  lose z1        sensor stops reporting (counts as missing after 60 s)
  back z1        sensor reports again
  irrigate 1     app button: water zone 1 for 60 s
  fertigate 2    app button: fertigate zone 2 for 60 s
  refill         app button: refill for 30 s
  stop           app button: Stop
  fresh          forget the Stop hold and zone rest times (switches all off first)
  help, quit
"""


class Real:
    """The real controller on a real Mega, fed with typed sensor values."""

    def __init__(self, transport_factory, clock=RealClock):
        self.transport_factory = transport_factory
        self.clock = clock
        self.values = {**{s: 60.0 for s in SOIL}, **{t: 70.0 for t in TANKS}}
        self.lost = set()
        self._seq, self._next_advert = 0, 0.0
        self.shown = None
        self._build()

    def _build(self):
        cfg = BleConfig()
        cfg = replace(cfg, tanks={t: TankCal(empty_mm=300, full_mm=60) for t in TANKS})
        self.pi = Controller(MegaLink(self.transport_factory, clock=self.clock), lambda: {"rain": False},
                             MemoryStorage(lambda severity, message: None), clock=self.clock,
                             settings=Settings(print_s=1e9, flow_check=False))
        self.pi._next_print = math.inf
        self.pi.apply_thresholds({"1": (30.0, 55.0), "2": (30.0, 55.0)}, "manual test")
        self.cache, _, _ = install(self.pi, cfg)
        self._next_advert = self.clock.now()

    def feed(self):
        """What the two ESP32 nodes would send, every 2 s."""
        if self.clock.now() < self._next_advert:
            return
        self._next_advert = self.clock.now() + 2.0
        self._seq += 1
        raw = {s: None if s in self.lost else round(2900 - self.values[s] * 16) for s in SOIL}
        raw.update({t: None if t in self.lost else round(300 - self.values[t] * 2.4) for t in TANKS})
        self.cache.feed(bp.encode(1, "soil", self._seq, *(raw[s] for s in SOIL)))
        self.cache.feed(bp.encode(3, "tanks", self._seq, *(raw[t] for t in TANKS)))

    def step(self):
        self.feed()
        self.pi.tick()
        on = " ".join(o for o in OUTPUTS if self.pi.link.state.get(o)) or "all off"
        if on != self.shown:
            self.shown = on
            print(f"MEGA    on: {on}")

    def send(self, ctype, **args):
        future = Future()
        self.pi._commands.put(({"id": 1, "type": ctype, "args": args}, future))
        self.step()
        print("answer: %s - %s" % future.result(0))

    def handle(self, words):
        word = words[0].lower()
        if word in ("irrigate", "fertigate"):
            self.send("water_zone", zone_id=int(words[1]), duration_s=60,
                      source="fert" if word == "fertigate" else "water")
        elif word == "refill":
            self.send("refill_tank", duration_s=30)
        elif word == "stop":
            self.send("stop_all")
        elif word == "lose":
            self.lost.update(names(words[1]))
        elif word == "back":
            self.lost.difference_update(names(words[1]))
        elif word == "fresh":
            self.pi.shutdown()
            self.shown = None
            self._build()
        else:
            sensors, pct = names(words[0]), float(words[1].rstrip("%"))
            if not 0 <= pct <= 100:
                raise ValueError("use a value from 0 to 100")
            for s in sensors:
                self.values[s] = pct
                self.lost.discard(s)
            self._next_advert = self.clock.now()      # send it at once

    def loop(self, lines):
        try:
            while True:
                self.step()
                try:
                    line = lines.get_nowait()
                except queue.Empty:
                    self.clock.sleep(self.pi.s.tick_s)
                    continue
                words = (line or "quit").split()
                if not words:
                    continue
                if words[0].lower() in ("quit", "exit"):
                    return
                if words[0].lower() == "help":
                    print(HELP)
                    continue
                try:
                    self.handle(words)
                except (ValueError, IndexError) as exc:
                    print(f"Not understood ({exc}). Type help.")
        finally:
            self.pi.shutdown()


def service_running():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "rayye-edge"]).returncode == 0
    except OSError:
        return False


def read_lines(lines):
    for line in sys.stdin:
        lines.put(line.strip())
    lines.put(None)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Typed sensor values on the real Mega (dry bench test)")
    parser.add_argument("--port", help="Mega serial port (default: the Arduino in /dev/serial/by-id)")
    args = parser.parse_args(argv)
    found = sorted(glob.glob("/dev/serial/by-id/*Arduino*"))
    port = args.port or (found[0] if found else None)
    if not port:
        sys.exit("No Arduino Mega found. Check the USB cable.")
    if service_running():
        sys.exit("rayye-edge is running and owns the Mega. First: sudo systemctl stop rayye-edge")
    print("DRY TEST ONLY: valves and relays will really switch, and the no-flow check is OFF.")
    if input("Is the power to BOTH pumps disconnected? Type yes: ").strip().lower() != "yes":
        sys.exit("Stopped. Disconnect pump power first.")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    lines = queue.Queue()

    def leave(*_):
        lines.put("quit")
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), leave)

    real = Real(lambda: SerialTransport(port))
    print(HELP)
    print("Start: all soil 60 %, both tanks 70 %. Type a value and press Enter.")
    threading.Thread(target=read_lines, args=(lines,), daemon=True).start()
    real.loop(lines)
    print("Everything off. To go back to normal: sudo systemctl start rayye-edge")


if __name__ == "__main__":
    main()
