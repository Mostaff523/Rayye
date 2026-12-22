"""BLE advertisement format of the ESP32 sensor nodes (firmware/esp32/rayye_node).

The nodes broadcast (no connection) manufacturer-specific data under company id
0xFFFF. Payload after the company id, little-endian (must match firmware config.h):

    [0]      format version: 1 = 2 channels, 2 = 4 channels
    [1]      role: 1 = soil, 2 = tanks
    [2]      node number N  -> node id "esp32-<N>"
    [3..6]   sequence counter, uint32 (+1 per new reading set, 0 after boot)
    then one uint16 per channel:
      format 1 (11 bytes, tanks esp32-3): water tank distance (mm), fert tank distance (mm)
      format 2 (15 bytes, soil esp32-1):  raw ADC 0-4095 for SM1A, SM1B, SM2A, SM2B

0xFFFF in a channel = no valid reading (that channel only). Any other format, a length
that does not match the format, an unknown role or node 0 -> not a Rayye advert (None).
Which channel names a node's values belong to is the Pi's config (ble_config.Node).
Pure functions, no I/O.
"""

import struct
from dataclasses import dataclass

COMPANY_ID = 0xFFFF
FORMAT_2CH = 1          # tanks node (and the 0.1.0 firmware)
FORMAT_4CH = 2          # soil node, firmware >= 0.2.0
FORMATS = {FORMAT_2CH: 2, FORMAT_4CH: 4}     # format -> number of channels
CHANNEL_INVALID = 0xFFFF
ROLE_SOIL = 1
ROLE_TANKS = 2
ROLE_NAMES = {ROLE_SOIL: "soil", ROLE_TANKS: "tanks"}

_HEADER = struct.Struct("<BBBI")     # 7 bytes
MAX_ADVERT = 31                      # legacy BLE advert, all AD structures together


def payload_len(fmt):
    """Bytes after the company id for an advert format."""
    return _HEADER.size + 2 * FORMATS[fmt]


def advert_len(fmt, name="esp32-1"):
    """Whole legacy advert as the firmware builds it: flags (3) + manufacturer data
    (2 header + 2 company id + payload) + complete local name (2 header + name)."""
    return 3 + (2 + 2 + payload_len(fmt)) + (2 + len(name))


@dataclass(frozen=True)
class Advert:
    node_id: str        # "esp32-1"
    role: str           # "soil" | "tanks"
    seq: int
    channels: tuple     # raw values in advert order, None = invalid


def encode(node, role, seq, *channels):
    """Payload bytes as the firmware builds them (without the company id). For tests/fakes.
    2 channels -> format 1, 4 channels -> format 2."""
    role_code = {v: k for k, v in ROLE_NAMES.items()}[role]
    fmt = next((f for f, n in FORMATS.items() if n == len(channels)), None)
    if fmt is None:
        raise ValueError(f"encode: need 2 or 4 channels, got {len(channels)}")
    chan = lambda v: CHANNEL_INVALID if v is None else int(v)
    return (_HEADER.pack(fmt, role_code, node, seq & 0xFFFFFFFF)
            + struct.pack(f"<{len(channels)}H", *(chan(v) for v in channels)))


def decode(payload):
    """Advert from the manufacturer-data payload (bytes after the company id), or None
    if it is not a Rayye node advert (other 0xFFFF users, unknown format, wrong length
    for its format, unknown role, node 0)."""
    if payload is None or len(payload) < _HEADER.size:
        return None
    payload = bytes(payload)
    fmt, role, node, seq = _HEADER.unpack_from(payload)
    if fmt not in FORMATS or len(payload) != payload_len(fmt) or role not in ROLE_NAMES or node == 0:
        return None
    raw = struct.unpack_from(f"<{FORMATS[fmt]}H", payload, _HEADER.size)
    return Advert(f"esp32-{node}", ROLE_NAMES[role], seq,
                  tuple(None if v == CHANNEL_INVALID else v for v in raw))
