#!/usr/bin/env python3
"""Upload a compiled rayye_node image to an ESP32 node over Wi-Fi (OTA).

    python firmware/esp32/tools/ota_upload.py rayye-esp32-1
    python firmware/esp32/tools/ota_upload.py 192.168.1.50 --node 1

Start it, then reset (power-cycle) the node: the node only listens for the first 45 s after
boot. The script keeps inviting the node for up to --wait seconds, then uploads.

The OTA password is read from the gitignored rayye_node/secrets.h (the same file the firmware
is built with). It is never taken from, or passed on, a command line, and never printed.
The transfer itself is done by espota.py from the installed esp32 Arduino core.
"""

import argparse
import importlib.util
import ipaddress
import re
import socket
import sys
import time
from pathlib import Path

SKETCH = Path(__file__).resolve().parent.parent / "rayye_node"
OTA_PORT = 3232                 # ArduinoOTA default
SLOT_SIZE = 0x1E0000            # app slot of the min_spiffs partition scheme (1,966,080)
CORE_DIRS = (Path("D:/arduino15"), Path.home() / "AppData/Local/Arduino15", Path.home() / ".arduino15")
ALLOWED_NODES = (1, 3, 4, 5, 6, 7, 8, 9)   # esp32-2 is retired


class OtaError(Exception):
    """A problem to show to the user as one line."""


def read_password(path):
    """OTA_PASSWORD from secrets.h. Error messages never contain file content."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise OtaError(f"{path} not found: copy secrets.example.h to secrets.h and fill it in") from None
    found = re.findall(r'^[ \t]*#[ \t]*define[ \t]+OTA_PASSWORD[ \t]+"([^"\\\r\n]*)"[ \t]*(?://.*)?$', text, re.M)
    if len(found) != 1:
        raise OtaError(f'{path}: need exactly one plain line  #define OTA_PASSWORD "..."  (no quote or backslash inside)')
    if len(found[0]) < 8 or found[0] == "change-me-ota":
        raise OtaError(f"{path}: OTA_PASSWORD is too short or still the example value")
    return found[0]


def node_number(host, node):
    """Node number from the host name (rayye-esp32-<N>) or --node; both must agree."""
    match = re.fullmatch(r"rayye-esp32-(\d)(?:\.local)?", host, re.I)
    named = int(match.group(1)) if match else None
    if named is None and node is None:
        raise OtaError("with an IP address also give --node 1 or --node 3")
    if named is not None and node is not None and named != node:
        raise OtaError(f"host {host} is node {named}, but --node {node} was given")
    number = named if named is not None else node
    if number not in ALLOWED_NODES:
        raise OtaError(f"node {number} is not a valid node (esp32-2 is retired)")
    return number


def check_image(path, node):
    """Refuse a wrong file or another node's image. Returns the firmware version."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        raise OtaError(f"{path} not found: compile first (command in rayye_node/config.h)") from None
    if data[:1] != b"\xe9":
        raise OtaError(f"{path} is not an ESP32 application image")
    if len(data) > SLOT_SIZE:
        raise OtaError(f"{path} is {len(data)} bytes, the OTA slot is {SLOT_SIZE}")
    tags = set(re.findall(rb"rayye-fw:esp32-(\d):(\d+\.\d+\.\d+)", data))
    if len(tags) != 1:
        raise OtaError(f"{path} has no Rayye firmware tag (merged/bootloader file, or fw older than 0.3.0?)")
    built_for, version = tags.pop()
    if int(built_for) != node:
        raise OtaError(f"{path} was built for esp32-{int(built_for)}, not esp32-{node}")
    return version.decode()


def find_espota(explicit):
    if explicit:
        if not Path(explicit).is_file():
            raise OtaError(f"{explicit} not found")
        return Path(explicit)
    def version(p):
        return tuple(int(n) for n in re.findall(r"\d+", p.parent.parent.name))
    for base in CORE_DIRS:
        found = [p for p in base.glob("packages/esp32/hardware/esp32/*/tools/espota.py") if version(p) >= (4,)]
        if found:
            return max(found, key=version)
    raise OtaError("espota.py of esp32 core 4.x not found: give its path with --espota")


def load_espota(path):
    spec = importlib.util.spec_from_file_location("espota", path)
    module = importlib.util.module_from_spec(spec)
    dont_write, sys.dont_write_bytecode = sys.dont_write_bytecode, True   # no __pycache__ in the core
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = dont_write
    return module


def resolve(host):
    """IPv4 address of the node, or None while its name is not known yet."""
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        pass
    name = host if "." in host else host + ".local"    # mDNS
    try:
        return socket.getaddrinfo(name, OTA_PORT, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
    except socket.gaierror:
        return None


def wait_for_name(host, deadline):
    while True:
        ip = resolve(host)
        if ip:
            return ip
        if time.monotonic() >= deadline:
            raise OtaError(f"the name {host} was not found. Reset the node (it is on Wi-Fi only for the first 45 s "
                           "after boot); same network? Or use the IP from its serial log with --node")
        time.sleep(0.5)


def invite_until(espota, deadline):
    """Make espota repeat its invitation until the node answers or the deadline passes.

    The invitation itself is the "is it up" test (no ping: firewalls often drop ping)."""
    once = espota.send_invitation_and_get_auth_challenge

    def invite(*args, **kwargs):
        while True:
            answer = once(*args, **kwargs)
            if answer[0] or time.monotonic() >= deadline:
                return answer
            time.sleep(0.5)

    espota.send_invitation_and_get_auth_challenge = invite


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", help="rayye-esp32-<N>, or the node's IP address (then also --node)")
    ap.add_argument("--node", type=int, help="node number; needed with an IP address")
    ap.add_argument("--bin", type=Path, help="image (default: rayye_node/build/node<N>/rayye_node.ino.bin)")
    ap.add_argument("--secrets", type=Path, default=SKETCH / "secrets.h", help="file with OTA_PASSWORD (default: rayye_node/secrets.h)")
    ap.add_argument("--wait", type=int, default=120, help="seconds to wait for the node (default 120)")
    ap.add_argument("--host-port", type=int, default=45454,
                    help="TCP port on this PC the node connects back to; allow it in the firewall (default 45454)")
    ap.add_argument("--espota", type=Path, help="path to espota.py (default: found in the installed esp32 core)")
    ap.add_argument("--check-only", action="store_true", help="check the image, password file and espota.py, send nothing")
    args = ap.parse_args(argv)
    try:
        node = node_number(args.host, args.node)
        image = args.bin or SKETCH / "build" / f"node{node}" / "rayye_node.ino.bin"
        version = check_image(image, node)
        password = read_password(args.secrets)
        espota = load_espota(find_espota(args.espota))
        print(f"image: esp32-{node} fw {version}, {image.stat().st_size} bytes")
        if args.check_only:
            print("checks OK, nothing sent")
            return 0
        print(f"waiting up to {args.wait} s for {args.host} - reset the node now ...", flush=True)
        deadline = time.monotonic() + args.wait
        ip = wait_for_name(args.host, deadline)
        espota.PROGRESS, espota.TIMEOUT = True, 2     # seconds per invitation
        invite_until(espota, deadline)
        # In-process call: the password does not appear in any process's command line.
        result = espota.serve(ip, "0.0.0.0", OTA_PORT, args.host_port, password, False, str(image))
    except OtaError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ncancelled", file=sys.stderr)
        return 1
    if result != 0:
        print("\nupload FAILED; the node keeps its old firmware. Reset it to open a new window.", file=sys.stderr)
        return 1
    print(f"\nupload done; check the serial log or a BLE scan: esp32-{node} should restart at seq 0 with fw {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
