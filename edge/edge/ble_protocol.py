"""BLE advertisement format of the ESP32 sensor nodes (firmware/esp32/rayye_node).

The nodes broadcast (no connection) manufacturer-specific data under company id
0xFFFF. Payload after the company id, little-endian (must match firmware config.h):

    [0]      format version (1)
    [1]      role: 1 = soil, 2 = tanks
    [2]      node number N  -> node id "esp32-<N>"
    [3..6]   sequence counter, uint32 (+1 per new reading set, 0 after boot)
    [7..8]   channel A, uint16   soil: raw ADC 0-4095 | tanks: water tank distance (mm)
    [9..10]  channel B, uint16   soil: raw ADC 0-4095 | tanks: fert tank distance (mm)

0xFFFF in a channel = no valid reading. Pure functions, no I/O.
"""

import struct
from dataclasses import dataclass

COMPANY_ID = 0xFFFF
FORMAT = 1
CHANNEL_INVALID = 0xFFFF
ROLE_SOIL = 1
ROLE_TANKS = 2
ROLE_NAMES = {ROLE_SOIL: "soil", ROLE_TANKS: "tanks"}

_LAYOUT = struct.Struct("<BBBIHH")   # 11 bytes


@dataclass(frozen=True)
class Advert:
    node_id: str        # "esp32-1"
    role: str           # "soil" | "tanks"
    seq: int
    a: int | None       # raw value, None = invalid
    b: int | None


def encode(node, role, seq, a, b):
    """Payload bytes as the firmware builds them (without the company id). For tests/fakes."""
    role_code = {v: k for k, v in ROLE_NAMES.items()}[role]
    chan = lambda v: CHANNEL_INVALID if v is None else int(v)
    return _LAYOUT.pack(FORMAT, role_code, node, seq & 0xFFFFFFFF, chan(a), chan(b))


def decode(payload):
    """Advert from the manufacturer-data payload (bytes after the company id), or None
    if it is not a Rayye node advert (other 0xFFFF users, wrong length/format/role)."""
    if payload is None or len(payload) != _LAYOUT.size:
        return None
    fmt, role, node, seq, a, b = _LAYOUT.unpack(bytes(payload))
    if fmt != FORMAT or role not in ROLE_NAMES or node == 0:
        return None
    chan = lambda v: None if v == CHANNEL_INVALID else v
    return Advert(f"esp32-{node}", ROLE_NAMES[role], seq, chan(a), chan(b))
