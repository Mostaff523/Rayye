"""Entry point for the systemd unit (edge/deploy/rayye-edge.service): python -m edge.service

Turns the settings in ~/rayye/edge.service.env into an `edge.main` command line, so the
unit file never holds a token and needs no shell script:

    RAYYE_PORT=/dev/ttyACM0   real Mega serial port ("sim" = Python simulated Mega)
    RAYYE_CLOUD=off           off | alpha | production
                              alpha = http://127.0.0.1:8001 through the SSH tunnel
                              production = RAYYE_PROD_URL (https only) and ONLY with ~/rayye/.device_token
    RAYYE_PROD_URL            production base URL (docs/RUNBOOK.md), required for RAYYE_CLOUD=production

Token (never printed, never on a command line): ~/rayye/.device_token (this Pi's own per-device
token, alpha.6) when that file exists, else ~/rayye/.alpha_token (shared token, alpha only).
    RAYYE_ARGS=               extra edge.main flags, e.g. RAYYE_ARGS="--sensors ble --ble tanks"
                              (double quotes around a value with spaces: bash and systemd both
                              strip them; unquoted, `. ./edge.service.env` in bash drops the flags)
    RAYYE_DB=data/edge.db     SQLite log (relative to ~/rayye)
    RAYYE_STATUS_S=60         status line in the journal every N s (edge.main default is 2 s)
    RAYYE_ALPHA_URL           override the alpha URL (default http://127.0.0.1:8001)
    RAYYE_MV1*, RAYYE_TUYA_DEVICES   ignored (MV1 was removed 2026-12-24): an old env file still
                              starts; the journal names the settings that can be deleted

SIMULATION_MODE is forced to true: edge.main refuses SIMULATION_MODE=false for now; the real
parts are chosen one by one (--port, --sensors ble in RAYYE_ARGS).
"""

import functools
import os
import shlex
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ALPHA_URL = "http://127.0.0.1:8001"
DEVICE_TOKEN_FILE = ".device_token"
ALPHA_TOKEN_FILE = ".alpha_token"
# Flags the service sets itself, or that only make sense in a test run.
RESERVED_FLAGS = ("--port", "--db", "--cloud", "--duration", "--scenario", "--mega-sim")
# Settings of the removed MV1 valve: old env files may still have them. Never an error.
OBSOLETE_ENV = ("RAYYE_MV1", "RAYYE_MV1_NAME", "RAYYE_MV1_IP", "RAYYE_MV1_DPS", "RAYYE_TUYA_DEVICES")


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
        token_file = token_path(base_dir)
        updates["API_BASE_URL"] = env.get("RAYYE_ALPHA_URL", "").strip() or ALPHA_URL
        updates["API_TOKEN"] = _read_token(token_file, cloud)
        argv.append("--cloud")
    elif cloud == "production":
        # Only with this Pi's own token: the shared token must never go to production from here.
        token_file = Path(base_dir) / DEVICE_TOKEN_FILE
        if not token_file.exists():
            raise ServiceConfigError(f"RAYYE_CLOUD=production needs this Pi's own token in {token_file} "
                                     f"(issue_device_token.py on production, docs/RUNBOOK.md) - use alpha or off")
        url = env.get("RAYYE_PROD_URL", "").strip().rstrip("/")
        if not url:
            raise ServiceConfigError("RAYYE_CLOUD=production needs RAYYE_PROD_URL (the production base URL "
                                     "from docs/RUNBOOK.md)")
        if not url.startswith("https://"):
            raise ServiceConfigError("RAYYE_PROD_URL must be an https:// URL (the token must not travel in clear text)")
        updates["API_BASE_URL"] = url
        updates["API_TOKEN"] = _read_token(token_file, cloud)
        argv.append("--cloud")
    elif cloud != "off":
        raise ServiceConfigError(f"RAYYE_CLOUD must be off, alpha or production, not {cloud!r}")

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


def token_path(base_dir=BASE_DIR):
    """~/rayye/.device_token if it exists, else ~/rayye/.alpha_token."""
    device = Path(base_dir) / DEVICE_TOKEN_FILE
    return device if device.exists() else Path(base_dir) / ALPHA_TOKEN_FILE


def _read_token(token_file, cloud):
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        raise ServiceConfigError(f"RAYYE_CLOUD={cloud} but {token_file} is missing or empty")
    if any(c.isspace() for c in token):
        raise ServiceConfigError(f"{token_file} must hold exactly one token (no spaces or extra lines)")
    return token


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
    token_note = ""
    if "API_TOKEN" in updates:      # the file name only, never its contents
        production = os.environ.get("RAYYE_CLOUD", "").strip().lower() == "production"
        token_note = f" | token file: {DEVICE_TOKEN_FILE if production else token_path(BASE_DIR).name}"
    print("rayye-edge: python -m edge.main " + " ".join(shlex.quote(a) for a in argv)
          + f" | cloud: {updates.get('API_BASE_URL', 'off')}{token_note} | status every {status_s:g} s", flush=True)
    obsolete = [name for name in OBSOLETE_ENV if name in os.environ]
    if obsolete:                    # names only, never the values
        print(f"rayye-edge: ignored, MV1 was removed (delete from edge.service.env): {', '.join(obsolete)}",
              flush=True)
    return edge_main.main(argv)


if __name__ == "__main__":
    sys.exit(main())
