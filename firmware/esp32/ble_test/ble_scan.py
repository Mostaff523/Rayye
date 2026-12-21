"""Rayye BLE concept test, Pi side: print packets from ble_test.ino for 60 s. Listens only."""
import asyncio
import struct
import time

from bleak import BleakScanner

seen = []


def on_advert(device, adv):
    p = adv.manufacturer_data.get(0xFFFF)
    if p is None or len(p) != 11:
        return
    fmt, role, node, seq, a, b = struct.unpack("<BBBIHH", p)
    if (fmt, role, node, a, b) != (1, 1, 9, 1234, 5678):
        return
    if seen and seen[-1] == seq:
        return
    seen.append(seq)
    print(f"{time.strftime('%H:%M:%S')}  {device.address}  seq={seq}  rssi={adv.rssi} dBm", flush=True)


async def main():
    print("Listening for esp32-9 for 60 s (Ctrl+C to stop)...", flush=True)
    async with BleakScanner(detection_callback=on_advert):
        await asyncio.sleep(60)
    if seen:
        print(f"\nDone: received {len(set(seen))} different packets, seq {min(seen)} to {max(seen)}")
    else:
        print("\nDone: nothing received from esp32-9")


asyncio.run(main())
