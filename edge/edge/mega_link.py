"""Pi side of the Pi <-> Mega serial link (PROTO=2, docs/SERIAL_PROTOCOL.md).

MegaLink follows SERIAL_PROTOCOL.md section 6:
  open -> wait for EVT BOOT -> VERSION (require PROTO=2) -> ALLOFF
       -> STATUS until STOPPING=0 -> run.
One command in flight, 500 ms reply timeout, one retry, two timeouts = link down.

PROTO=2 safe shutdown: ALLOFF, the link watchdog and a max-ON cap make the Mega stop
the pumps at once and close the valves 1 s after the last pump stopped (STOPPING=1
meanwhile; SET x 1 gets NAK BUSY). So an ACK of ALLOFF does NOT mean "all off": only
the pumps are known OFF until a STATUS says otherwise.

The link talks to a *transport* with three methods, so the same code drives the
real board, the C++ firmware simulator or the Python simulator:
    open()                      # opening a real port resets the Mega
    write_line(text)            # without "\\n"
    read_line(timeout) -> str | None
    close()

Clock: any object with now() (seconds, monotonic) and sleep(seconds).
"""

import logging
import queue
import subprocess
import threading
import time

log = logging.getLogger("rayye.mega")

PROTO = "2"
OUTPUTS = ("SV1", "SV2", "SV3", "SV4", "P1", "P2")
PUMPS = ("P1", "P2")

REPLY_TIMEOUT_S = 0.5
BOOT_WAIT_S = 5.0
KEEPALIVE_S = 0.8          # protocol: something every 1 s; keep a margin
MAX_LINE_LEN = 64
PUMP_RUNDOWN_S = 1.0       # pumps OFF -> wait this long -> valves OFF (both sides use it)
STOP_WAIT_S = 2.5          # handshake: how long STOPPING=1 may last before we give up


class LinkDown(Exception):
    """No reply twice in a row, or the port failed. Close and reconnect."""


class ProtocolMismatch(Exception):
    """The Mega speaks another PROTO. The Pi must not drive outputs."""


class RealClock:
    @staticmethod
    def now():
        return time.monotonic()

    @staticmethod
    def sleep(seconds):
        if seconds > 0:
            time.sleep(seconds)


def parse_kv(tokens):
    """['SV1=0', 'UP=12'] -> {'SV1': '0', 'UP': '12'}. Bare words are skipped."""
    out = {}
    for tok in tokens:
        if "=" in tok:
            key, _, value = tok.partition("=")
            out[key.upper()] = value
    return out


class Reply:
    def __init__(self, ok, tokens):
        self.ok = ok
        self.tokens = tokens

    @property
    def reason(self):
        return self.tokens[0] if (not self.ok and self.tokens) else None

    def __repr__(self):
        return f"{'ACK' if self.ok else 'NAK'} {' '.join(self.tokens)}"


class MegaLink:

    def __init__(self, transport_factory, clock=RealClock):
        self.transport_factory = transport_factory
        self.clock = clock
        self.transport = None

        self.ready = False            # handshake done, safe to send SETs
        self.needs_handshake = False  # BOOT seen / reboot detected
        self.version = {}

        # What the Mega reported last (ACKs, STATUS, EVTs).
        self.state = {name: False for name in OUTPUTS}
        self.latched = set()          # MAXON latches
        self.stopping = False         # Mega safe shutdown in progress (STATUS STOPPING=1)
        self.pumps_off_at = float("-inf")  # when a pump was last seen going OFF
        self.trips = None
        self.up_ms = None
        self.flow_pulses = None
        self.last_status_at = None

        self.events = []              # (name, detail) for the controller
        self._counter = 0
        self._last_sent = float("-inf")

    # ------------------------------------------------------------ connection
    def connect(self):
        """Steps 1-3 of section 6. Raises LinkDown or ProtocolMismatch."""
        self.close()
        self.transport = self.transport_factory()
        try:
            self.transport.open()
        except OSError as error:
            self.transport = None
            raise LinkDown(f"cannot open port: {error}") from error

        deadline = self.clock.now() + BOOT_WAIT_S
        while self.clock.now() < deadline:
            line = self._read(deadline - self.clock.now())
            if line and line.startswith("EVT BOOT"):
                break
        else:
            log.info("No EVT BOOT within %.0f s (port already open?) - carrying on", BOOT_WAIT_S)

        self.handshake()

    def handshake(self):
        self.ready = False
        self.needs_handshake = False     # an EVT BOOT during this sets it again
        self._write("")                  # flush any half line on the Mega

        reply = self.command("VERSION")
        if not reply.ok:
            raise LinkDown(f"VERSION refused: {reply}")
        self.version = parse_kv(reply.tokens)
        if self.version.get("PROTO") != PROTO:
            raise ProtocolMismatch(
                f"Mega reports PROTO={self.version.get('PROTO', '?')}, edge needs PROTO={PROTO}")
        log.info("Mega FW=%s PROTO=%s RELAY6=%s MASTER=%s",
                 self.version.get("FW"), self.version.get("PROTO"),
                 self.version.get("RELAY6"), self.version.get("MASTER"))

        self.command("ALLOFF")
        self.trips = None
        self.up_ms = None
        self.flow_pulses = None
        self.status()
        if not self.wait_stopped(STOP_WAIT_S):
            raise LinkDown(f"Mega still STOPPING {STOP_WAIT_S:.1f} s after ALLOFF")
        self.ready = True

    def wait_stopped(self, timeout):
        """Poll STATUS until the Mega's safe shutdown is over (STOPPING=0). The polls
        also keep the link watchdog fed. Returns False on timeout."""
        deadline = self.clock.now() + timeout
        while self.stopping:
            if self.clock.now() >= deadline:
                return False
            self.clock.sleep(0.1)
            self.status()
        return True

    def close(self):
        self.ready = False
        if self.transport is not None:
            try:
                self.transport.close()
            except OSError:
                pass
        self.transport = None

    # --------------------------------------------------------------- commands
    def command(self, cmd, *args):
        """Send one command, return its Reply. Retries once; raises LinkDown."""
        if self.transport is None:
            raise LinkDown("not connected")
        self._counter = self._counter % 999_999_999 + 1
        cid = f"c{self._counter}"
        line = " ".join((cmd, cid) + tuple(str(a) for a in args))

        for attempt in (1, 2):
            self._write(line)
            deadline = self.clock.now() + REPLY_TIMEOUT_S
            while True:
                remaining = deadline - self.clock.now()
                if remaining <= 0:
                    break
                text = self._read(remaining)
                if text is None:
                    break
                tokens = text.split()
                if tokens[0] in ("ACK", "NAK") and len(tokens) >= 2 and tokens[1] == cid:
                    reply = Reply(tokens[0] == "ACK", tokens[2:])
                    if reply.ok:
                        self._on_ack(cmd, reply.tokens)
                    else:
                        self._on_nak(cmd, args, reply)
                    return reply
                # other id (late reply to a timed-out command) or EVT: already handled
            log.warning("No reply to '%s' (attempt %d)", line, attempt)

        self.ready = False
        raise LinkDown(f"no reply to '{line}' twice")

    def set_output(self, name, on):
        return self.command("SET", name, 1 if on else 0)

    def status(self):
        return self.command("STATUS")

    def keepalive(self):
        if self.clock.now() - self._last_sent >= KEEPALIVE_S:
            self.command("PING")

    def poll(self):
        """Read lines that arrived between commands (EVTs)."""
        if self.transport is None:
            return
        while self._read(0) is not None:
            pass

    def take_events(self):
        events, self.events = self.events, []
        return events

    # ----------------------------------------------------------------- lines
    def _write(self, line):
        if len(line) > MAX_LINE_LEN:
            raise ValueError(f"line too long for the Mega: {line!r}")
        try:
            self.transport.write_line(line)
        except OSError as error:
            self.ready = False
            raise LinkDown(f"write failed: {error}") from error
        self._last_sent = self.clock.now()

    def _read(self, timeout):
        """Next ACK/NAK/EVT line (EVTs are handled here), or None on timeout."""
        deadline = self.clock.now() + max(0.0, timeout)
        while True:
            try:
                raw = self.transport.read_line(max(0.0, deadline - self.clock.now()))
            except OSError as error:
                self.ready = False
                raise LinkDown(f"read failed: {error}") from error
            if raw is None:
                return None
            text = raw.strip()
            if text.startswith(("ACK ", "NAK ", "EVT ")):
                log.debug("<< %s", text)
                if text.startswith("EVT "):
                    self._on_evt(text.split())
                return text
            # anything else (bootloader noise) is ignored, per the protocol
            if self.clock.now() >= deadline:
                return None

    # ---------------------------------------------------------------- replies
    def _on_ack(self, cmd, tokens):
        cmd = cmd.upper()
        if cmd == "SET":
            for name, value in parse_kv(tokens).items():
                if name in self.state:
                    self._set_state(name, value == "1")
                    if value == "0":
                        self.latched.discard(name)
        elif cmd == "ALLOFF":
            # Safe shutdown started: pumps are OFF now, valves follow <= 1 s later.
            self._safe_shutdown_started()
            self.latched.clear()
        elif cmd == "STATUS":
            self._on_status(parse_kv(tokens))

    def _on_nak(self, cmd, args, reply):
        if reply.reason == "MAXON" and args:
            name = str(args[0]).upper()
            self.latched.add(name)
            self._set_state(name, False)
            self.events.append(("MAXON_NAK", name))
        elif reply.reason == "BUSY" and args:
            # Safe shutdown in progress: not an error, decide again once STOPPING=0.
            self.stopping = True
            self.events.append(("BUSY", str(args[0]).upper()))
        else:
            log.error("Mega refused '%s %s': %s (edge bug)", cmd, " ".join(map(str, args)), reply.reason)
            self.events.append(("NAK", f"{cmd} {reply.reason}"))

    def _on_status(self, kv):
        for name in OUTPUTS:
            if name in kv:
                self._set_state(name, kv[name] == "1")
        if "STOPPING" in kv:
            self.stopping = kv["STOPPING"] == "1"
        else:
            log.error("STATUS without STOPPING (PROTO=2 field): %s", kv)
        latched = kv.get("MAXON", "-")
        self.latched = set() if latched == "-" else set(latched.split(","))

        try:
            up = int(kv["UP"])
            trips = int(kv["TRIPS"])
        except (KeyError, ValueError):
            log.error("STATUS without UP/TRIPS: %s", kv)
            return
        if self.up_ms is not None and up < self.up_ms:
            # UP went down: the Mega rebooted and we missed EVT BOOT.
            self.events.append(("REBOOT_DETECTED", f"UP {self.up_ms} -> {up}"))
            self.needs_handshake = True
        elif self.trips is not None and trips > self.trips:
            self.events.append(("TRIPS", f"{self.trips} -> {trips}"))
        self.up_ms = up
        self.trips = trips
        if "FLOW" in kv:
            try:
                self.flow_pulses = int(kv["FLOW"])
            except ValueError:
                pass
        self.last_status_at = self.clock.now()

    def _on_evt(self, tokens):
        name = tokens[1] if len(tokens) > 1 else "?"
        if name == "BOOT":
            self._all_off()               # a reboot drops everything at once
            self.stopping = False
            self.latched.clear()
            self.trips = None
            self.up_ms = None
            self.flow_pulses = None
            reason = tokens[2] if len(tokens) > 2 else "UNKNOWN"
            self.events.append(("BOOT", reason))
            self.needs_handshake = True
        elif name == "WATCHDOG":
            self._safe_shutdown_started()
            if self.trips is not None:
                self.trips += 1       # so the next STATUS does not report it twice
            self.events.append(("WATCHDOG", "ALLOFF"))
        elif name == "MAXON" and len(tokens) > 2:
            # PROTO=2: the output is latched and the WHOLE system does a safe shutdown.
            out = tokens[2].upper()
            self.latched.add(out)
            self._safe_shutdown_started()
            self.events.append(("MAXON", out))
        else:
            self.events.append(("EVT", " ".join(tokens[1:])))

    def _all_off(self):
        for name in OUTPUTS:
            self._set_state(name, False)

    def _safe_shutdown_started(self):
        """Pumps OFF now; valves stay as reported until STATUS shows them closed."""
        for name in PUMPS:
            self._set_state(name, False)
        self.stopping = True

    def _set_state(self, name, on):
        if name in PUMPS and self.state.get(name) and not on:
            self.pumps_off_at = self.clock.now()
        self.state[name] = on

    def valves_may_close(self):
        """Pi's own sequencing (section 6.9): every pump OFF for >= 1 s."""
        return (not any(self.state[p] for p in PUMPS)
                and self.clock.now() - self.pumps_off_at >= PUMP_RUNDOWN_S)


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------
class SerialTransport:
    """Real board over USB (pyserial). Opening the port resets the Mega."""

    def __init__(self, port, baud=115200):
        self.port = port
        self.baud = baud
        self.ser = None
        self._buf = b""

    def open(self):
        import serial  # pyserial; only needed for the real board
        self.ser = serial.Serial(self.port, self.baud, timeout=0.1)
        self._buf = b""

    def write_line(self, line):
        self.ser.write((line + "\n").encode("ascii"))

    def read_line(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            waiting = self.ser.in_waiting
            if waiting:
                self._buf += self.ser.read(waiting)
            if b"\n" in self._buf:
                line, _, self._buf = self._buf.partition(b"\n")
                return line.decode("ascii", errors="replace")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self.ser.timeout = min(remaining, 0.1)
            self._buf += self.ser.read(1)

    def close(self):
        if self.ser is not None:
            self.ser.close()
            self.ser = None


class ProcessTransport:
    """firmware/mega/host_test/mega_sim (the real firmware compiled for the PC),
    talking over stdin/stdout. Starting the process = a Mega power-on."""

    def __init__(self, path):
        self.path = path
        self.proc = None
        self.lines = queue.Queue()

    def open(self):
        self.proc = subprocess.Popen(
            [self.path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._reader, args=(self.proc, self.lines), daemon=True).start()

    @staticmethod
    def _reader(proc, lines):
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)  # EOF

    def write_line(self, line):
        if self.proc is None or self.proc.poll() is not None:
            raise OSError("mega_sim is not running")
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def read_line(self, timeout):
        try:
            line = self.lines.get(timeout=timeout) if timeout > 0 else self.lines.get_nowait()
        except queue.Empty:
            return None
        if line is None:
            raise OSError("mega_sim exited")
        return line

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
