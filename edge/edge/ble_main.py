"""Shortcut: `python -m edge.ble_main ARGS` = `python -m edge.main --sensors ble ARGS`.

The BLE flags live in edge/main.py (--sensors ble, --ble, --ble-config, --ble-adapter, --refill).
"""

import sys

import edge.main as edge_main


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    return edge_main.main(["--sensors", "ble", *argv])


if __name__ == "__main__":
    sys.exit(main())
