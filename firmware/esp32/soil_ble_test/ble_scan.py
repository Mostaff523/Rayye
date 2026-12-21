"""Rayye BLE test, Pi side: print every Rayye node advert for 60 s. Listens only, sends nothing."""
import asyncio
import struct
import time

from bleak import BleakScanner

last_seq = {}
count = {}


def on_advert(device, adv):
    p = adv.manufacturer_data.get(0xFFFF)
    if p is None or len(p) != 11:
        return
    fmt, role, node, seq, a, b = struct.unpack("<BBBIHH", p)
    if fmt != 1 or role not in (1, 2) or node == 0:
        return
    if last_seq.get(node) == seq:
        return                       # same reading repeated by the radio
    last_seq[node] = seq
    count[node] = count.get(node, 0) + 1
    chan = lambda v: "invalid" if v == 0xFFFF else str(v)
    print(f"{time.strftime('%H:%M:%S')}  esp32-{node} {'soil' if role == 1 else 'tanks'}  "
          f"seq={seq}  A={chan(a)}  B={chan(b)}  rssi={adv.rssi} dBm", flush=True)


async def main():
    print("Listening for Rayye nodes for 60 s (Ctrl+C to stop)...", flush=True)
    async with BleakScanner(detection_callback=on_advert):
        await asyncio.sleep(60)
    if count:
        for n, c in sorted(count.items()):
            print(f"\nDone: esp32-{n}: {c} new readings received, last seq {last_seq[n]}")
    else:
        print("\nDone: nothing received from any Rayye node")


asyncio.run(main())
