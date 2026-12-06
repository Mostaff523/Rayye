"""MV1 - Tuya smart motorised valve on the main line after P1, controlled by the Pi.

Two drivers behind the same interface (edge/main.py does not care which one it gets):

    MV1Valve       SIMULATED (default, `--mv1 sim`): no hardware, 0.5 s "travel".
    TuyaMV1Valve   REAL (`--mv1 tuya`): talks to the valve over the local Wi-Fi with tinytuya.
                   The Tuya device id and local key are read at run time from a tinytuya
                   wizard devices.json ON THE PI (`--tuya-devices` / RAYYE_TUYA_DEVICES,
                   default ~/rayye/devices.json). They are never stored in the repo and never
                   appear in a log line, an error text, status() or the status line.

Interface:
    valve.open()  -> True once the valve reports OPEN; raises MV1Error on failure / timeout
    valve.close() -> True once the valve reports CLOSED; raises MV1Error on failure / timeout
    valve.state   -> "open" | "closed" | "unknown"   (P1 is only allowed with "open")
    valve.simulated -> bool
    valve.read_state() -> state (one status read, no movement)
    valve.status() -> {"id": "MV1", "state": ..., "simulated": ..., "driver": ...}

open()/close() block (they run in MV1Control's worker thread in edge/main.py). A failure or a
timeout makes MV1Control.failed non-empty, which edge/main.py turns into the "MV1 failure"
lockout (during a run's opening or stopping phase) - the same path as before.
"""

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger("rayye.mv1")

# Simulated travel time of a motorised ball valve (real ones take ~3-10 s).
SIM_TRAVEL_S = 0.5

# Real driver timing. One open()/close() takes at most about
# travel_timeout_s + one socket timeout (~18 s), well inside main's mv1_timeout_s (30 s)
# and the unit's TimeoutStopSec (60 s, shutdown = ALLOFF + MV1 close).
TUYA_TRAVEL_TIMEOUT_S = 15.0
TUYA_POLL_S = 1.0
TUYA_SOCKET_TIMEOUT_S = 3.0
TUYA_RESEND_S = 5.0        # re-send the set command this often while the state does not match


class MV1Error(Exception):
    """open()/close() did not reach the target. The text never contains the id or key."""


class MV1ConfigError(Exception):
    """devices.json missing / unreadable / ambiguous, or tinytuya not installed."""


class MV1Valve:
    """SIMULATED MV1 (the default)."""

    driver = "sim"

    def __init__(self, travel_s: float = SIM_TRAVEL_S):
        self.simulated = True
        self._travel_s = travel_s
        self.state = "closed"  # safe default: assume closed at start-up
        log.warning("MV1 running in SIMULATED mode (use --mv1 tuya for the real valve)")

    def open(self) -> bool:
        return self._move("open")

    def close(self) -> bool:
        return self._move("closed")

    def read_state(self) -> str:
        return self.state

    def _move(self, target: str) -> bool:
        if self.state == target:
            return True
        log.info("MV1 [SIMULATED] %s -> %s", self.state, target)
        time.sleep(self._travel_s)
        self.state = target
        return True

    def status(self) -> dict:
        return {"id": "MV1", "state": self.state, "simulated": self.simulated, "driver": self.driver}


# --------------------------------------------------------------------------
# Real driver (tinytuya)
# --------------------------------------------------------------------------
def load_tuya_device(path, name=None):
    """Pick MV1 out of a tinytuya wizard devices.json (a JSON list of devices).

    name: the device name in the Tuya app (case-insensitive). None = the file must hold
    exactly one device. Returns {"id", "key", "ip", "version", "name"}. Error texts name the
    file and the device names, never an id or a key.
    """
    path = Path(path).expanduser()
    try:
        devices = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MV1ConfigError(f"Tuya devices file not found: {path} (run the tinytuya wizard on the Pi, "
                             f"or set --tuya-devices / RAYYE_TUYA_DEVICES)") from None
    except (OSError, ValueError) as error:
        raise MV1ConfigError(f"Tuya devices file {path} is not readable JSON ({type(error).__name__})") from None
    if isinstance(devices, dict):
        devices = [devices]
    if not isinstance(devices, list) or not all(isinstance(d, dict) for d in devices):
        raise MV1ConfigError(f"Tuya devices file {path}: expected a list of devices")
    names = [str(d.get("name", "?")) for d in devices]
    if name:
        chosen = [d for d in devices if str(d.get("name", "")).strip().lower() == name.strip().lower()]
        if len(chosen) != 1:
            raise MV1ConfigError(f"Tuya devices file {path}: {len(chosen)} devices named {name!r} "
                                 f"(names in the file: {', '.join(names) or 'none'})")
    else:
        chosen = devices
        if len(chosen) != 1:
            raise MV1ConfigError(f"Tuya devices file {path} holds {len(devices)} devices - pick MV1 with "
                                 f"--mv1-name / RAYYE_MV1_NAME (names: {', '.join(names) or 'none'})")
    d = chosen[0]
    dev_id, key = str(d.get("id") or "").strip(), str(d.get("key") or "").strip()
    if not dev_id or not key:
        raise MV1ConfigError(f"Tuya device {d.get('name', '?')!r} in {path} has no id or no local key "
                             f"(re-run the tinytuya wizard)")
    try:
        version = float(d.get("version") or 3.3)
    except (TypeError, ValueError):
        version = 3.3
    return {"id": dev_id, "key": key, "ip": str(d.get("ip") or "").strip(),
            "version": version, "name": str(d.get("name") or "MV1")}


class TuyaMV1Valve:
    """REAL MV1 over the local Tuya protocol (tinytuya.OutletDevice, one switch data point).

    dps: the data point that opens/closes the valve (Tuya valves: "1", True = open).
    Every move is confirmed by reading the data point back; no confirmation within
    travel_timeout_s -> state "unknown" + MV1Error (-> MV1 failure lockout in edge/main.py).
    """

    driver = "tuya"

    def __init__(self, device, dps="1", open_value=True, address=None,
                 travel_timeout_s=TUYA_TRAVEL_TIMEOUT_S, poll_s=TUYA_POLL_S,
                 socket_timeout_s=TUYA_SOCKET_TIMEOUT_S, resend_s=TUYA_RESEND_S,
                 tinytuya_module=None, sleep=time.sleep, monotonic=time.monotonic):
        if tinytuya_module is None:
            try:
                import tinytuya as tinytuya_module
            except ImportError:
                raise MV1ConfigError("--mv1 tuya needs the 'tinytuya' package: pip install -r requirements.txt") from None
        # tinytuya's own DEBUG lines can show payloads / session keys: keep them out of the
        # journal even when edge.main runs with -v (root logger at DEBUG).
        logging.getLogger("tinytuya").setLevel(logging.WARNING)
        self.simulated = False
        self.state = "unknown"     # never assume: P1 needs a confirmed "open"
        self.name = device.get("name", "MV1")
        self._secrets = tuple(s for s in (device["id"], device["key"]) if s)
        self._dps = str(dps)
        self._open_value = open_value
        self._travel_timeout_s = travel_timeout_s
        self._poll_s = poll_s
        self._resend_s = resend_s
        self._sleep = sleep
        self._now = monotonic
        self._lock = threading.Lock()   # one Tuya conversation at a time
        address = address or device.get("ip") or "Auto"   # "Auto" = tinytuya finds it on the LAN (slow)
        self._dev = tinytuya_module.OutletDevice(
            device["id"], address, device["key"], version=device.get("version", 3.3),
            connection_timeout=socket_timeout_s, connection_retry_limit=1, connection_retry_delay=1)
        for setter, value in (("set_socketTimeout", socket_timeout_s), ("set_socketRetryLimit", 1)):
            if hasattr(self._dev, setter):
                getattr(self._dev, setter)(value)
        log.info("MV1 driver: Tuya device %r at %s (protocol %s, data point %s)", self.name,
                 "auto-discovery" if address == "Auto" else address, device.get("version", 3.3), self._dps)

    def __repr__(self):            # never print the device object (it holds the key)
        return f"<TuyaMV1Valve {self.name!r} state={self.state}>"

    # ----------------------------------------------------------- interface
    def open(self) -> bool:
        return self._move("open")

    def close(self) -> bool:
        return self._move("closed")

    def read_state(self) -> str:
        """One status read; updates and returns self.state ("unknown" if the read fails)."""
        with self._lock:
            value, error = self._read()
        self.state = self._state_of(value) if error is None else "unknown"
        if error:
            log.warning("MV1 state read failed: %s", error)
        return self.state

    def status(self) -> dict:
        return {"id": "MV1", "state": self.state, "simulated": False, "driver": self.driver}

    # ------------------------------------------------------------ internals
    def _move(self, target):
        want = self._open_value if target == "open" else (not self._open_value)
        if not self._lock.acquire(timeout=self._travel_timeout_s):
            raise MV1Error(f"MV1 (tuya) busy: another command did not finish within {self._travel_timeout_s:g} s")
        try:
            start = self._now()
            deadline = start + self._travel_timeout_s
            log.info("MV1 [tuya] %s -> %s", self.state, target)
            last_error, sent_at = None, None
            while True:
                if sent_at is None or self._now() - sent_at >= self._resend_s:
                    sent_at = self._now()
                    error = self._send(want)
                    if error:
                        last_error = f"set failed: {error}"
                value, error = self._read()
                if error is None and value == want:
                    self.state = target
                    log.info("MV1 [tuya] %s (confirmed after %.1f s)", target, self._now() - start)
                    return True
                if error:
                    last_error = f"status read failed: {error}"
                elif value is not None:
                    last_error = f"data point {self._dps} still {value!r}"
                else:
                    last_error = f"data point {self._dps} missing from the status reply"
                if self._now() >= deadline:
                    break
                self._sleep(self._poll_s)
            self.state = "unknown"
            raise MV1Error(f"MV1 (tuya) not confirmed '{target}' within {self._travel_timeout_s:g} s"
                           f" ({last_error})")
        finally:
            self._lock.release()

    def _send(self, value):
        """Set the data point. Returns an error text or None."""
        try:
            reply = self._dev.set_value(self._dps, value)
        except Exception as error:  # noqa: BLE001 - socket / crypto errors are failures, not crashes
            return self._redact(f"{type(error).__name__}: {error}")
        return self._reply_error(reply)

    def _read(self):
        """(value of the data point or None, error text or None)."""
        try:
            reply = self._dev.status()
        except Exception as error:  # noqa: BLE001
            return None, self._redact(f"{type(error).__name__}: {error}")
        error = self._reply_error(reply)
        if error:
            return None, error
        if not isinstance(reply, dict) or not isinstance(reply.get("dps"), dict):
            return None, "no status reply"
        return reply["dps"].get(self._dps), None

    def _reply_error(self, reply):
        """tinytuya reports errors as {"Error": text, "Err": code, ...}; keep only text + code."""
        if isinstance(reply, dict) and ("Error" in reply or "Err" in reply):
            return self._redact(f"{reply.get('Error', 'error')} (Err {reply.get('Err', '?')})")
        return None

    def _state_of(self, value):
        if value is None:
            return "unknown"
        return "open" if value == self._open_value else "closed"

    def _redact(self, text):
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text


# --------------------------------------------------------------------------
# Selection (edge/main.py: --mv1 / RAYYE_MV1)
# --------------------------------------------------------------------------
MV1_DRIVERS = ("sim", "tuya")


def make_mv1(driver="sim", devices_path=None, name=None, address=None, dps="1",
             travel_s=SIM_TRAVEL_S, tinytuya_module=None, **tuya_kwargs):
    """The MV1 driver selected by the setting. Raises MV1ConfigError for a bad tuya setup."""
    if driver == "sim":
        return MV1Valve(travel_s=travel_s)
    if driver == "tuya":
        if not devices_path:
            raise MV1ConfigError("--mv1 tuya needs a devices.json path (--tuya-devices / RAYYE_TUYA_DEVICES)")
        device = load_tuya_device(devices_path, name=name)
        return TuyaMV1Valve(device, dps=dps, address=address, tinytuya_module=tinytuya_module, **tuya_kwargs)
    raise MV1ConfigError(f"unknown MV1 driver {driver!r} (choose {', '.join(MV1_DRIVERS)})")
