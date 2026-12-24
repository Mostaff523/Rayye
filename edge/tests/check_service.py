"""Offline checks for the systemd launcher (edge/service.py) and the unit files in deploy/.

    python -m tests.check_service
"""

import configparser
import contextlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import edge.service as service
from edge.service import ServiceConfigError, build

EDGE = Path(__file__).resolve().parents[1]
DEPLOY = EDGE / "deploy"
FAKE_TOKEN = "test-token-not-real"


def fails(env, base, text):
    try:
        build(env, base)
    except ServiceConfigError as error:
        assert text in str(error), (text, str(error))
        return
    raise AssertionError(f"accepted {env}")


def t_defaults(base):
    argv, updates, status_s = build({}, base)
    assert argv == ["--port", "/dev/ttyACM0", "--db", str(base / "data" / "edge.db")], argv
    assert updates == {"SIMULATION_MODE": "true"}, "no cloud by default"
    assert status_s == 60
    argv, _, _ = build({"RAYYE_PORT": "sim", "RAYYE_DB": "/var/x.db" if os.name != "nt" else "C:/x.db"}, base)
    assert "--port" not in argv and argv[-1].endswith("x.db"), argv
    argv, _, s = build({"RAYYE_PORT": "/dev/serial/by-id/usb-Arduino_Mega-if00", "RAYYE_STATUS_S": "0.1",
                        "RAYYE_ARGS": "--sensors ble --ble 'soil,tanks' --refill"}, base)
    assert argv[:2] == ["--port", "/dev/serial/by-id/usb-Arduino_Mega-if00"]
    assert argv[-5:] == ["--sensors", "ble", "--ble", "soil,tanks", "--refill"] and s == 1.0, (argv, s)


def t_cloud(base):
    fails({"RAYYE_CLOUD": "alpha"}, base, ".alpha_token is missing or empty")
    (base / ".alpha_token").write_text("   \n")
    fails({"RAYYE_CLOUD": "alpha"}, base, "missing or empty")
    (base / ".alpha_token").write_text(FAKE_TOKEN + "\n")
    argv, updates, _ = build({"RAYYE_CLOUD": " Alpha "}, base)
    assert argv[-1] == "--cloud" and updates["API_TOKEN"] == FAKE_TOKEN
    assert updates["API_BASE_URL"] == "http://127.0.0.1:8001"
    assert FAKE_TOKEN not in " ".join(argv), "token never on the command line"
    _, updates, _ = build({"RAYYE_CLOUD": "alpha", "RAYYE_ALPHA_URL": "http://127.0.0.1:9001"}, base)
    assert updates["API_BASE_URL"] == "http://127.0.0.1:9001"
    fails({"RAYYE_CLOUD": "production"}, base, "needs this Pi's own token")
    fails({"RAYYE_CLOUD": "yes"}, base, "must be off, alpha or production")


FAKE_DEVICE_TOKEN = "rdt_fake-device-token-not-real"
PROD_URL = "https://rayye-api.italynorth.cloudapp.azure.com"     # docs/RUNBOOK.md


def t_device_token_preferred(base):
    # .device_token (this Pi's own token) wins over .alpha_token when it exists; the shared
    # alpha token keeps working without it. Neither is ever on the command line.
    (base / ".alpha_token").write_text(FAKE_TOKEN + "\n")
    _, updates, _ = build({"RAYYE_CLOUD": "alpha"}, base)
    assert updates["API_TOKEN"] == FAKE_TOKEN and service.token_path(base).name == ".alpha_token"
    (base / ".device_token").write_text(FAKE_DEVICE_TOKEN + "\n")
    argv, updates, _ = build({"RAYYE_CLOUD": "alpha"}, base)
    assert updates["API_TOKEN"] == FAKE_DEVICE_TOKEN and service.token_path(base).name == ".device_token"
    assert FAKE_DEVICE_TOKEN not in " ".join(argv) and FAKE_TOKEN not in " ".join(argv)
    (base / ".device_token").write_text("\n")
    fails({"RAYYE_CLOUD": "alpha"}, base, ".device_token is missing or empty")   # no silent fallback
    (base / ".device_token").write_text("two tokens\n")
    fails({"RAYYE_CLOUD": "alpha"}, base, "exactly one token")
    (base / ".device_token").unlink()
    # Default behaviour unchanged: no RAYYE_CLOUD -> no cloud, no token read.
    _, updates, _ = build({}, base)
    assert updates == {"SIMULATION_MODE": "true"}, updates


def t_production_gate(base):
    # Production only with .device_token AND RAYYE_CLOUD=production AND an https RAYYE_PROD_URL.
    (base / ".alpha_token").write_text(FAKE_TOKEN + "\n")
    env = {"RAYYE_CLOUD": "production", "RAYYE_PROD_URL": PROD_URL}
    fails(env, base, "needs this Pi's own token")                    # shared alpha token never used
    (base / ".device_token").write_text(FAKE_DEVICE_TOKEN + "\n")
    fails({"RAYYE_CLOUD": "production"}, base, "needs RAYYE_PROD_URL")
    fails({"RAYYE_CLOUD": "production", "RAYYE_PROD_URL": "http://rayye-api.italynorth.cloudapp.azure.com"},
          base, "must be an https:// URL")
    argv, updates, _ = build(dict(env, RAYYE_PROD_URL=PROD_URL + "/"), base)
    assert updates["API_BASE_URL"] == PROD_URL and updates["API_TOKEN"] == FAKE_DEVICE_TOKEN
    assert argv[-1] == "--cloud" and FAKE_DEVICE_TOKEN not in " ".join(argv)
    # The URL alone never switches production on.
    _, updates, _ = build({"RAYYE_PROD_URL": PROD_URL}, base)
    assert "API_BASE_URL" not in updates


def t_bench_flag(base):
    # The no-flow check is only turned off if the env file asks for it.
    argv, _, _ = build({"RAYYE_PORT": "/dev/ttyACM0"}, base)
    assert "--bench" not in argv, argv
    argv, _, _ = build({"RAYYE_PORT": "/dev/ttyACM0", "RAYYE_ARGS": "--bench"}, base)
    assert argv[:2] == ["--port", "/dev/ttyACM0"] and argv[-1] == "--bench", argv


def t_bad_settings(base):
    fails({"RAYYE_PORT": "  "}, base, "RAYYE_PORT is empty")
    for flag in ("--port COM3", "--db=x.db", "--cloud", "--duration 5", "--scenario noflow", "--mega-sim x"):
        fails({"RAYYE_ARGS": flag}, base, "must not contain")
    fails({"RAYYE_ARGS": "--source 'fert"}, base, "RAYYE_ARGS")
    fails({"RAYYE_STATUS_S": "often"}, base, "RAYYE_STATUS_S")


def t_main_wiring(base):
    # main(): env applied before edge.main runs, quieter status line, config error -> exit 2.
    import edge.main as edge_main
    seen = {}
    real_main, real_settings, real_env = edge_main.main, edge_main.Settings, dict(os.environ)

    def fake_main(argv):
        seen["argv"], seen["sim"], seen["print_s"] = argv, os.environ["SIMULATION_MODE"], edge_main.Settings().print_s
        return 0
    try:
        edge_main.main = fake_main
        os.environ.update({"RAYYE_PORT": "sim", "RAYYE_CLOUD": "off", "RAYYE_STATUS_S": "30",
                           "SIMULATION_MODE": "false", "RAYYE_ARGS": "--source fert"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert service.main() == 0
        assert seen["sim"] == "true" and seen["print_s"] == 30.0, seen
        assert seen["argv"][-2:] == ["--source", "fert"] and "cloud: off" in out.getvalue()
        assert "MV1" not in out.getvalue()
        # An env file from before MV1 was removed: starts, names the settings, not their values.
        os.environ.update({"RAYYE_MV1": "tuya", "RAYYE_TUYA_DEVICES": "/old/devices.json"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert service.main() == 0
        assert "ignored, MV1 was removed" in out.getvalue(), out.getvalue()
        assert "RAYYE_MV1, RAYYE_TUYA_DEVICES" in out.getvalue() and "/old/" not in out.getvalue(), out.getvalue()
        os.environ["RAYYE_CLOUD"] = "production"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert service.main() == 2
        assert "config error" in err.getvalue()
        # Startup line names the token FILE, never the token.
        real_base = service.BASE_DIR
        service.BASE_DIR = base
        (base / ".alpha_token").write_text(FAKE_TOKEN + "\n")
        os.environ.update({"RAYYE_CLOUD": "alpha"})
        out = io.StringIO()
        real_build = service.build
        service.build = lambda env: real_build(env, base)
        try:
            with contextlib.redirect_stdout(out):
                assert service.main() == 0
        finally:
            service.build, service.BASE_DIR = real_build, real_base
        assert "token file: .alpha_token" in out.getvalue() and FAKE_TOKEN not in out.getvalue(), out.getvalue()
    finally:
        edge_main.main, edge_main.Settings = real_main, real_settings
        os.environ.clear()
        os.environ.update(real_env)


def unit(name):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string((DEPLOY / name).read_text(encoding="utf-8").replace("\\\n", " "))
    return parser


def t_unit_files(base):
    u = unit("rayye-edge.service")
    s = u["Service"]
    assert s["ExecStart"] == "/home/mostaff523/rayye/.venv/bin/python -m edge.service"
    assert s["WorkingDirectory"] == "/home/mostaff523/rayye" and s["User"] == "mostaff523"
    assert s["EnvironmentFile"] == "/home/mostaff523/rayye/edge.service.env"
    assert s["KillSignal"] == "SIGTERM" and int(s["TimeoutStopSec"]) >= 35, "room for the safe stop"
    assert s["Restart"] == "on-failure" and s["RestartPreventExitStatus"] == "2"
    assert "Install" in u and u["Install"]["WantedBy"] == "multi-user.target"
    t = unit("rayye-alpha-tunnel.service")["Service"]
    assert "-L 8001:127.0.0.1:8001" in " ".join(t["ExecStart"].split()) and "BatchMode=yes" in t["ExecStart"]
    for name in ("rayye-edge.service", "rayye-alpha-tunnel.service", "edge.service.env.example"):
        text = (DEPLOY / name).read_text(encoding="utf-8")
        assert "API_TOKEN=" not in text and "Bearer" not in text, f"{name}: no secrets in deploy files"
        assert "\r" not in text, f"{name}: must have LF line endings for the Pi"
    # The example env file parses into settings the launcher accepts.
    env = {}
    for line in (DEPLOY / "edge.service.env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip()
    assert set(env) == {"RAYYE_PORT", "RAYYE_CLOUD", "RAYYE_ARGS", "RAYYE_DB", "RAYYE_STATUS_S"}, env
    argv, updates, _ = build(env, base)
    assert argv[:2] == ["--port", "/dev/ttyACM0"] and "API_TOKEN" not in updates
    # Every value - and every commented RAYYE_ARGS example - must be ONE shell word, because
    # README step 6 sources the file in bash (2026-12-12: an unquoted `--bench --no-refill`
    # ran `--no-refill` as a command and dropped the flags). bash and systemd both strip the
    # double quotes; shlex.split stands in for that here.
    import shlex
    for line in (DEPLOY / "edge.service.env.example").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.lstrip("#").strip().partition("=")
        if sep and key.startswith("RAYYE_") and key.isidentifier() and value:
            assert len(shlex.split(value)) == 1, f"quote this value (bash would drop words): {line!r}"
    examples = [line.lstrip("#").strip().partition("=")[2]
                for line in (DEPLOY / "edge.service.env.example").read_text(encoding="utf-8").splitlines()
                if line.lstrip("#").strip().startswith("RAYYE_ARGS=")]
    assert '"--bench --no-refill"' in examples, examples
    argv, _, _ = build(dict(env, RAYYE_ARGS=shlex.split('"--bench --no-refill"')[0]), base)
    assert argv[-2:] == ["--bench", "--no-refill"], argv
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert "RAYYE_ARGS=--bench --no-refill" not in readme and "`RAYYE_ARGS=--sensors ble`" not in readme


TESTS = [
    ("Defaults, sim port, extra flags", t_defaults),
    ("Cloud: alpha token from file, production refused", t_cloud),
    ("Token file: .device_token preferred, .alpha_token fallback, never printed", t_device_token_preferred),
    ("Production only with .device_token + RAYYE_CLOUD=production + https URL", t_production_gate),
    ("--bench only via RAYYE_ARGS (off by default)", t_bench_flag),
    ("Bad settings -> config error (exit 2, no restart)", t_bad_settings),
    ("main(): env before edge.main, SIMULATION_MODE forced, quiet status, old MV1 settings ignored", t_main_wiring),
    ("Unit files + example env", t_unit_files),
]


def main():
    print("RAYYE - SYSTEMD SERVICE DIAGNOSTICS (offline)")
    for i, (title, fn) in enumerate(TESTS, 1):
        print(f"\nTest {i}: {title}")
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            fn(Path(folder))
        print("PASSED")
    print(f"\nALL {len(TESTS)} SERVICE TESTS PASSED")


if __name__ == "__main__":
    main()
