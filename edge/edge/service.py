"""Entry point for the systemd unit (edge/deploy/rayye-edge.service): python -m edge.service

Turns the settings in ~/rayye/edge.service.env into an `edge.main` command line, so the
unit file never holds a token and needs no shell script:

    RAYYE_PORT=/dev/ttyACM0   real Mega serial port ("sim" = Python simulated Mega)
    RAYYE_CLOUD=off           off | alpha  (alpha = http://127.0.0.1:8001 through the SSH tunnel,
                              token read from ~/rayye/.alpha_token; production is refused for now)
    RAYYE_ARGS=               extra edge.main flags, e.g. --sensors ble --ble tanks
    RAYYE_DB=data/edge.db     SQLite log (relative to ~/rayye)
    RAYYE_STATUS_S=60         status line in the journal every N s (edge.main default is 2 s)
    RAYYE_ALPHA_URL           override the alpha URL (default http://127.0.0.1:8001)
    RAYYE_MV1=sim             sim | tuya - read by edge.main itself (with RAYYE_TUYA_DEVICES,
                              RAYYE_MV1_NAME, RAYYE_MV1_IP, RAYYE_MV1_DPS); the Tuya id + key
                              stay in devices.json and never reach a command line

SIMULATION_MODE is forced to true: edge.main refuses SIMULATION_MODE=false for now; the real
parts are chosen one by one (--port, --sensors ble in RAYYE_ARGS, RAYYE_MV1=tuya).
"""

import functools
import os
import shlex
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ALPHA_URL = "http://127.0.0.1:8001"
# Flags the service sets itself, or that only make sense in a test run.
RESERVED_FLAGS = ("--port", "--db", "--cloud", "--duration", "--scenario", "--mega-sim")


class ServiceConfigError(Exception):
    pass


def build(env, base_dir=BASE_DIR):
    """(edge.main argv, env vars to set, status print interval s) from the service env. Pure."""
    argv = []
    updates = {"SIMULATION_MODE": "true"}

    port = env.get("RAYYE_PORT", "/dev/ttyACM0").strip()
    if not port:
        raise ServiceConfigError("RAYYE_PORT is empty (use /dev/ttyACM0, a /dev/serial/by-id/... path, or sim)")
    if port != "sim":
        argv += ["--port", port]

    db = env.get("RAYYE_DB", "").strip() or "data/edge.db"
    argv += ["--db", str(Path(db) if Path(db).is_absolute() else Path(base_dir) / db)]

    cloud = env.get("RAYYE_CLOUD", "off").strip().lower()
    if cloud == "alpha":
        token_file = Path(base_dir) / ".alpha_token"
        try:
            token = token_file.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
        if not token:
            raise ServiceConfigError(f"RAYYE_CLOUD=alpha but {token_file} is missing or empty")
        updates["API_BASE_URL"] = env.get("RAYYE_ALPHA_URL", "").strip() or ALPHA_URL
        updates["API_TOKEN"] = token
        argv.append("--cloud")
    elif cloud == "production":
        raise ServiceConfigError("RAYYE_CLOUD=production is not ready: production runs API 0.3.2 and "
                                 "rayyeport is not registered there (docs/STATUS.md) - use alpha or off")
    elif cloud != "off":
        raise ServiceConfigError(f"RAYYE_CLOUD must be off or alpha, not {cloud!r}")

    try:
        extra = shlex.split(env.get("RAYYE_ARGS", ""))
    except ValueError as error:
        raise ServiceConfigError(f"RAYYE_ARGS: {error}") from None
    for flag in RESERVED_FLAGS:
        if any(a == flag or a.startswith(flag + "=") for a in extra):
            raise ServiceConfigError(f"RAYYE_ARGS must not contain {flag} (set by the service, or test-only)")
    argv += extra

    try:
        status_s = float(env.get("RAYYE_STATUS_S", "") or 60)
    except ValueError:
        raise ServiceConfigError("RAYYE_STATUS_S must be a number of seconds") from None
    return argv, updates, max(1.0, status_s)


def main():
    try:
        argv, updates, status_s = build(os.environ)
    except ServiceConfigError as error:
        print(f"rayye-edge: config error: {error}", file=sys.stderr)
        return 2
    os.environ.update(updates)       # before edge.config is imported: it reads the env once
    import edge.main as edge_main
    # Quieter journal: edge.main builds Settings() itself, so default its status interval here.
    edge_main.Settings = functools.partial(edge_main.Settings, print_s=status_s)
    print("rayye-edge: python -m edge.main " + " ".join(shlex.quote(a) for a in argv)
          + f" | cloud: {updates.get('API_BASE_URL', 'off')} | status every {status_s:g} s", flush=True)
    return edge_main.main(argv)


if __name__ == "__main__":
    sys.exit(main())
