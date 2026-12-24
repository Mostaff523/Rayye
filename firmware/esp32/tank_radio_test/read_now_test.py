"""Rayye radio test, Pi side: send "read now" to the test ESP32 (node 9) while scanning, measure the answers.

    python read_now_test.py                  20 requests, then one held for 30 s (about 1.5 min)
    python read_now_test.py --selftest       checks the arithmetic, no Bluetooth needed

Part 1: every request gets a new number; the delay runs from handing it to Bluetooth (BlueZ) until the
scan sees that number come back. No answer within 10 s = missed.
Part 2: one request stays on air while the node answers every 0.5 s, as during pumping. The longest
silence is what counts against the 15 s limit.

Sends Bluetooth adverts only. No Mega, no cloud, no pump. Needs bleak (its dbus-fast is used to send).
Message layout: see tank_radio_test.ino.
"""

import argparse
import asyncio
import random
import statistics
import struct
import sys
import time

COMPANY_ID = 0xFFFF
NODE = 9
TIMEOUT_S = 10.0
ADVERT_PATH = "/org/rayye/readnow"
ANSWER = struct.Struct("<BBBIBHH")


def request(number):
    return bytes([0xA1, NODE, number])


def parse(payload):
    """(sequence, request number, packets heard, ms waited in the node) or None."""
    if payload is None or len(payload) != ANSWER.size:
        return None
    fmt, role, node, seq, number, count, waited = ANSWER.unpack(bytes(payload))
    return (seq, number, count, waited) if (fmt, role, node) == (4, 2, NODE) else None


def silence(times, start, end):
    """Longest time without a new answer between start and end."""
    points = [start, *times, end]
    return max(b - a for a, b in zip(points, points[1:]))


def report(delays, node_waits, held, hold_s):
    """held = (start, end, [(time, sequence)]) or None. Returns the text lines."""
    got = [d for d in delays if d is not None]
    lines = ["", "=== Result", f"Part 1: {len(delays)} requests, {len(got)} answered, {len(delays) - len(got)} missed "
             f"(no answer within {TIMEOUT_S:.0f} s)"]
    if got:
        lines.append(f"  delay request -> answer: min {min(got):.2f} s, median {statistics.median(got):.2f} s, "
                     f"max {max(got):.2f} s")
        lines.append(f"  of this inside the node: median {statistics.median(node_waits):.0f} ms")
    if held:
        start, end, answers = held
        if answers:
            sent = answers[-1][1] - answers[0][1] + 1
            lines.append(f"Part 2: request held {hold_s:.0f} s: {len(answers)} of {sent} answers received "
                         f"({1 - len(answers) / sent:.0%} missed)")
        else:
            lines.append(f"Part 2: request held {hold_s:.0f} s: no answer at all")
        lines.append(f"  longest silence: {silence([t for t, _ in answers], start, end):.2f} s (the pump would stop at 15 s)")
    return lines


def make_advert(number, interval):
    from dbus_fast import Variant
    from dbus_fast.constants import PropertyAccess
    from dbus_fast.service import ServiceInterface, dbus_property, method

    class Advert(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.LEAdvertisement1")

        @method()
        def Release(self):
            pass

        @dbus_property(access=PropertyAccess.READ)
        def Type(self) -> "s":
            return "broadcast"

        @dbus_property(access=PropertyAccess.READ)
        def ManufacturerData(self) -> "a{qv}":
            return {COMPANY_ID: Variant("ay", request(number))}

        # Optional in BlueZ, may need its experimental mode. Milliseconds.
        @dbus_property(access=PropertyAccess.READ, disabled=not interval)
        def MinInterval(self) -> "u":
            return interval

        @dbus_property(access=PropertyAccess.READ, disabled=not interval)
        def MaxInterval(self) -> "u":
            return interval
    return Advert()


class Sender:
    """One BlueZ advertisement at a time."""

    def __init__(self, adapter, interval):
        self.adapter, self.interval = adapter, interval
        self.active = None

    async def open(self):
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        path = f"/org/bluez/{self.adapter}"
        proxy = self.bus.get_proxy_object("org.bluez", path, await self.bus.introspect("org.bluez", path))
        self.manager = proxy.get_interface("org.bluez.LEAdvertisingManager1")
        return self

    async def _register(self, number):
        advert = make_advert(number, self.interval)
        self.bus.export(ADVERT_PATH, advert)
        try:
            await self.manager.call_register_advertisement(ADVERT_PATH, {})
        except BaseException:
            self.bus.unexport(ADVERT_PATH, advert)
            raise
        self.active = advert

    async def start(self, number):
        from dbus_fast import DBusError
        await self.stop()
        try:
            await self._register(number)
        except DBusError as error:
            if not self.interval:
                raise
            print(f"  Bluetooth refused the {self.interval} ms send interval ({error}); using its default")
            self.interval = 0
            await self._register(number)

    async def stop(self):
        if self.active:
            advert, self.active = self.active, None
            try:
                await self.manager.call_unregister_advertisement(ADVERT_PATH)
            finally:
                self.bus.unexport(ADVERT_PATH, advert)


async def run(args):
    from bleak import BleakScanner
    answers = asyncio.Queue()
    last_seq = [None]

    def on_advert(device, adv):
        a = parse(adv.manufacturer_data.get(COMPANY_ID))
        if a and a[0] != last_seq[0]:
            last_seq[0] = a[0]
            answers.put_nowait((time.monotonic(), adv.rssi, a))

    async def wait_for(number, until):
        while (left := until - time.monotonic()) > 0:
            try:
                at, rssi, a = await asyncio.wait_for(answers.get(), left)
            except asyncio.TimeoutError:
                break
            if number is None or a[1] == number:
                return at, rssi, a
        return None

    scanner_args = {"bluez": {"adapter": args.adapter}}
    async with BleakScanner(detection_callback=on_advert, **scanner_args):
        print("Listening for the test node esp32-9 (up to 20 s)...", flush=True)
        first = await wait_for(None, time.monotonic() + 20)
        if not first:
            print("esp32-9 not heard. Is the sketch running (serial monitor), and Bluetooth on (bluetoothctl show)?")
            return 1
        print(f"Heard it, rssi {first[1]} dBm. Sending requests.", flush=True)
        sender = await Sender(args.adapter, args.interval).open()
        number, delays, waits, held = random.randint(1, 255), [], [], None
        try:
            for i in range(1, args.requests + 1):
                number = number % 255 + 1
                start = time.monotonic()
                await sender.start(number)
                got = await wait_for(number, start + TIMEOUT_S)
                await sender.stop()
                delays.append(got and got[0] - start)
                if got:
                    waits.append(got[2][3])
                    print(f"  {i:3}  number {number:3}  answered after {got[0] - start:5.2f} s  rssi {got[1]} dBm", flush=True)
                else:
                    print(f"  {i:3}  number {number:3}  MISSED", flush=True)
                await asyncio.sleep(random.uniform(0.5, 1.5))
            if args.hold:
                number = number % 255 + 1
                print(f"Holding request {number} for {args.hold:.0f} s...", flush=True)
                start = time.monotonic()
                await sender.start(number)
                got = []
                while (a := await wait_for(number, start + args.hold)):
                    got.append((a[0], a[2][0]))
                held = (start, start + args.hold, got)
        finally:
            await sender.stop()
    print("\n".join(report(delays, waits, held, args.hold)))
    print(f"  send interval: {f'{sender.interval} ms asked' if sender.interval else 'Bluetooth default'}"
          " (the ESP32 serial log shows the real gaps)")
    return 0 if delays and None not in delays else 1


def selftest():
    p = ANSWER.pack(4, 2, NODE, 70000, 5, 3, 12)
    assert len(p) == 12 and parse(p) == (70000, 5, 3, 12)
    assert parse(p[:-1]) is None and parse(None) is None and parse(ANSWER.pack(4, 2, 3, 1, 5, 3, 12)) is None
    assert request(200) == b"\xa1\x09\xc8"
    assert silence([], 0, 30) == 30 and silence([1, 2, 10], 0, 12) == 8
    text = "\n".join(report([0.5, None, 1.5], [10, 20], (0.0, 5.0, [(1.0, 10), (1.5, 11), (3.0, 13)]), 5.0))
    assert "2 answered, 1 missed" in text and "median 1.00 s" in text and "3 of 4 answers" in text and "2.00 s" in text
    assert "no answer at all" in "\n".join(report([None], [], (0.0, 5.0, []), 5.0))
    print("selftest passed")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Send \"read now\" to the test ESP32 and measure the answers")
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--hold", type=float, default=30.0, metavar="S", help="part 2, 0 = skip")
    parser.add_argument("--interval", type=int, default=100, metavar="MS", help="wanted send interval, 0 = Bluetooth default")
    parser.add_argument("--adapter", default="hci0")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("stopped")
        return 1


if __name__ == "__main__":
    sys.exit(main())
