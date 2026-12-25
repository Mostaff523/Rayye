# Rayye – System walkthrough (viva notes)

A plain-language tour of the whole system, for explaining it out loud. Every claim
below was checked against the code on 2026-12-02 (firmware 0.3.0 / PROTO=2, edge
`main.py` with `--bench` and `refill_tank`, backend 0.4.0-alpha.5, ESP32 node fw 0.1.0). Each section ends with
**"Open:"** – the file and function to show if an examiner asks "where is that?".

Numbers marked *placeholder* are working values that still need confirming on the real
hardware (see `docs/STATUS.md`, "Waiting on Mostafa").

---

## 1. The big picture

```
 ESP32 sensor nodes ──BLE adverts──►  Raspberry Pi (edge)  ──USB serial──►  Arduino Mega ──► relays
 (soil, tank levels)                  * decides everything                  * only switches
                                      * safety rules, local SQLite          * watchdogs, safe shutdown
                                             │  ▲
                              polls commands │  │ telemetry, ACKs
                                             ▼  │
                                  Cloud (FastAPI on Azure VM)
                                  * stores, relays, alerts – never switches
                                             ▲
                                             │ HTTPS + Firebase ID token
                                        Flutter app
```

**One sentence:** the Pi is the only decision-maker; the Mega is a dumb-but-safe switch
board; the cloud is a mailbox and a history book; the app is a remote control that can
only *ask*.

Why this split (from `docs/DECISIONS.md`):
- **Pi decides** so watering keeps working when the internet or cloud is down, and so
  there is never a second controller fighting the first.
- **Mega only executes** but owns the last-resort safety (watchdogs, safe shutdown order,
  max-ON cap), because it is the part physically closest to the relays and the simplest
  to reason about.
- **Cloud never switches anything**: it stores what the Pi reports and relays what the
  user asks. Its old `tick()` loop is now monitoring-only.
- **Commands reach the Pi by polling**, so the Pi needs no open inbound port.

The hydraulic layout every rule is built around:

```
water tank ──SV1──┐
                  ├──► P1 (main pump) ──► MV1 (motorised valve) ──► flow meter ──┬──SV3──► Zone 1
fert. tank ──SV2──┘                                                            └──SV4──► Zone 2

well ──► P2 (submersible) ──► water tank      (P2's role is an assumption)
```

SV1–SV4, P1 and P2 are relays on the Mega. MV1 is a Tuya Wi-Fi valve driven by the Pi
(currently a simulated driver, `edge/edge/mv1_tuya.py`).

**Open:** [edge/edge/interlocks.py](../edge/edge/interlocks.py) (docstring drawing),
[edge/edge/main.py](../edge/edge/main.py) (module docstring).

---

## 2. How a "water Zone 1" command travels from the app to the relay

### Step 1 – App sends the request
The user taps the pump button on a zone. `togglePump()` calls `waterZone()` (or
`stopAll()` if that zone is already watering). `waterZone()` clamps the run to 1–600 s
(default 60 s) and calls `_postCommand()`, which sends

```
POST /commands
{"device_id": "rayyeport", "type": "water_zone",
 "args": {"zone_id": 1, "duration_s": 60, "source": "water"}, "ttl_s": 120}
Authorization: Bearer <Firebase ID token>
```

`_request()` gets the token from the signed-in Firebase user; on a 401 it forces one
token refresh and tries once more.

The app talks to the real API only when built with `--dart-define=RAYYE_BACKEND=api`;
the default is the simulated service.

**Open:** [app/lib/services/irrigation/api_irrigation_service.dart](../app/lib/services/irrigation/api_irrigation_service.dart)
– `togglePump`, `waterZone`, `_postCommand`, `_request`;
[irrigation_backend.dart](../app/lib/services/irrigation/irrigation_backend.dart) – `IrrigationBackend.create`.

### Step 2 – Cloud checks who is asking and queues the command
- `app_auth()` → `principal()`: accepts the device token, or a Firebase ID token that
  `FirebaseVerifier.verify()` validates (RS256, Google's public certs, `aud` = project id,
  `iss`, `exp`/`iat`, non-empty `sub`) **and** whose UID is in `RAYYE_FIREBASE_ALLOWED_UIDS`.
  An empty allowlist refuses everyone (fail closed) – anyone can sign up in the app, and
  these routes move water. Bad token → 401, valid but not listed → 403.
- `CommandIn` validates the body: type is one of `water_zone`, `stop_all`,
  `set_actuator`, `reset_lockout`, `refill_tank`; `duration_s` 1–600 for runs
  (`MAX_RUN_S = 600`, same as the Pi's limit) and 1–300 for `refill_tank`
  (`MAX_REFILL_S = 300`, same as the Pi's refill cap); `ttl_s` 10–600, default 120.
  For `set_actuator` and `refill_tank` the actuator (P2 for a refill) must exist and be
  enabled in the registry (else 422 / 409).
- `command_create()` checks the device is a registered `raspberry-pi` and the zone
  exists, then inserts the row as `queued` with `expires_at = now + ttl_s`.

Why a TTL: a "water Zone 1" must not run an hour later when the Pi comes back online.
`expire_commands()` (called from the monitoring `tick()` every second) marks old ones
`expired`.

**Open:** [backend/app/main.py](../backend/app/main.py) – `app_auth`, `principal`, `tick`;
[backend/app/firebase_auth.py](../backend/app/firebase_auth.py) – `FirebaseVerifier.verify`;
[backend/app/control.py](../backend/app/control.py) – `CommandIn`, `command_create`, `expire_commands`.

### Step 3 – The Pi polls, remembers, then hands it to the control thread
- `CommandPoller.poll_once()` runs every 5 s on its own thread:
  `GET /devices/rayyeport/commands` with the device token. The cloud's `command_poll()`
  returns every unexpired `queued`/`delivered` command and marks them `delivered`.
- `CommandPoller._handle()` gives **exactly-once execution**:
  - new id → `storage.begin_command()` writes it to the edge SQLite **before** it runs;
  - seen before with a stored result → only re-send that ACK, never run it again;
  - seen before **without** a result (the Pi died mid-command) → ACK `failed`, never re-run.
- The poller never touches hardware. It calls `Controller.submit_command()`, which puts
  the command on a queue and waits up to 15 s. If the control loop never picked it up,
  the command is cancelled and ACKed `failed` – it can't run late.

**Open:** [edge/edge/cloud.py](../edge/edge/cloud.py) – `CommandPoller.poll_once`, `_handle`, `_ack`;
[edge/edge/main.py](../edge/edge/main.py) – `Controller.submit_command`, `_run_commands`.

### Step 4 – The controller decides whether to accept it
On the control thread, `execute_command()` → `_cmd_water_zone()` refuses (ACK `rejected`)
if: the zone or source is unknown; the duration is missing or above `max_run_s` (600 s);
`_cmd_busy()` says a run is already going, manual outputs are on, MV1 failed or is
moving, or the Mega is mid-shutdown; or `_inhibit()` says lockout / PROTO mismatch /
Mega link down / tank empty / rain. Otherwise `_start_run()` begins the run and the ACK is
`done` – which means **the run started**, not finished.

A commanded run ignores wet soil (the user asked for it), but **every safety stop still
applies**. "A command can ask, it cannot override" (docstring of `execute_command`).

The poller stores the result (`finish_command`) and POSTs the ACK. The cloud's
`command_ack()` is idempotent: the same result again → 200 `duplicate: true`; a different
result → 409. A late ACK for an expired command is still recorded ("the Pi's truth wins").

**Open:** [edge/edge/main.py](../edge/edge/main.py) – `execute_command`, `_cmd_water_zone`,
`_cmd_busy`, `_inhibit`, `_start_run`; [backend/app/control.py](../backend/app/control.py) – `command_ack`.

### Step 5 – Opening the water path, then the pump
The controller ticks every 0.2 s (`Controller.tick`). In phase `opening` (`_decide`):
1. MV1 is asked to open (`MV1Control.request`) – on a worker thread, because a real
   motorised valve takes seconds and the Mega keep-alive must not wait.
2. The source valve (SV1) and zone valve (SV3) are marked as wanted ON.
3. `_reconcile()` sends `SET SV1 1` and `SET SV3 1` – each first checked by
   `check_switch_on()` against the hard interlocks.
4. Only when `_pump_allowed()` sees MV1 **open** and the Mega **reporting** SV1 and SV3 ON
   does P1 become wanted. Reconcile checks the interlocks again and sends `SET P1 1`.
   The phase becomes `running`.
5. If the path is not open within `mv1_timeout_s + 5` (35 s) → lockout.

`_reconcile()` always sends in a fixed order: pumps OFF → valves OFF → valves ON → pumps ON.

**Open:** [edge/edge/main.py](../edge/edge/main.py) – `tick`, `_decide` (`opening` branch),
`_reconcile`, `_pump_allowed`, `MV1Control`.

### Step 6 – Over the serial line to the Mega
`MegaLink.command()` writes one text line with a fresh id, e.g. `SET c42 P1 1`, and waits
0.5 s for `ACK c42 P1=1` or `NAK c42 <reason>`. No reply → send once more → still nothing
→ `LinkDown` (the run stops; see §3).

On the Mega, `pollSerial()` collects the line and `handleLine()` parses it. For `SET` it
validates the id, output name and value, **feeds the link watchdog**, refuses with
`NAK MAXON` if the output is latched or `NAK BUSY` if a safe shutdown is running, then
calls `setOutput()`. That switches the **master supply relay on first, waits 50 ms**, then
drives the relay pin. The pin level comes from `levelFor()`: the 6-channel board is
active-LOW (confirmed on the bench 2026-12-01).

**Open:** [edge/edge/mega_link.py](../edge/edge/mega_link.py) – `MegaLink.command`, `set_output`;
[firmware/mega/rayye_mega/rayye_mega.ino](../firmware/mega/rayye_mega/rayye_mega.ino) – `handleLine`,
`setOutput`, `levelFor`; [config.h](../firmware/mega/rayye_mega/config.h) – `OUTPUTS[]` pin map.

### Step 7 – The app follows the command
`_follow()` polls `GET /commands/{id}` every 2 s until the status is no longer
`queued`/`delivered` (it gives up 15 s after expiry). `done` → the zone shows "Watering"
for the run length; `rejected`/`failed`/`expired` → a warning with the Pi's reason.

### Step 8 – The run ends
In `running`, `_decide` stops the run when the commanded duration is reached (for automatic
runs: soil wet, sensors missing, or 10 min max), or on any inhibit. `_stop_run()` sets P1
OFF and moves to `stopping`. The `stopping` branch turns **all pumps OFF first**. The
valves only go OFF once `MegaLink.valves_may_close()` says every pump has been OFF ≥ 1 s.
Then MV1 is closed and the phase returns to `idle`.

---

## 3. The edge controller's decisions (the "brain")

Everything happens in `Controller.tick()` (every 0.2 s):
1. run queued cloud commands (`_run_commands`);
2. keep the Mega link alive, read events, poll `STATUS` (every 10 s idle, 1 s while busy,
   0.25 s while the Mega is stopping – `_schedule_status`);
3. read sensors (`read_sensors`) and poll MV1;
4. compute flow (`_track_flow`), check interlocks on what the Mega **reports**
   (`_check_interlocks`), expire manual outputs (`_manual_tick`);
5. decide (`_decide`), then make the Mega match (`_reconcile`) and `PING` if nothing was
   sent for 0.8 s (`keepalive`);
6. every 30 s save telemetry and queue cloud records (outbox).

**Automatic watering rule** (`Settings`, `_decide` idle branch):
- Zone moisture = **mean of its two sensors** that are reporting (`_moisture`).
- Start a zone when moisture < `dry_pct` 30 % and it has soaked for `soak_s` 15 min
  since its last run. If both zones are dry, the **driest** goes first.
- Stop when moisture ≥ `wet_pct` 45 %, the zone's sensors stop reporting, or after
  `max_run_s` 10 min (well below the Mega's 30 min cap).
- Automatic runs never start while `_inhibit()` is true, MV1 is moving, manual outputs
  are on, or a P2 refill is running.

**Source choice** (`select_source` hook): manual `--source water|fert`, or by local hour
(`--source schedule --fert-hours 6,18`). The fertigation trigger itself is still open.

**Plain stops vs lockouts** – the key idea:
- *Plain stop* (clears by itself, run may restart later): tank empty, rain, Mega link
  down, PROTO mismatch, soil wet, soil sensors missing, max run time, commanded duration.
- *Lockout* (a fault that needs a human): see §5.

**No-flow detection** (`_track_flow`, `_no_flow`): flow is computed from the Mega's
`FLOW` pulse counter (450 pulses/L, *placeholder*) over a 5 s window. If P1 has been on
for more than `flow_grace_s` 8 s and flow < 0.5 L/min → lockout ("dry-running pump?").
The check is **on by default, including with a real Mega** (`--port`). `main()` turns
`flow_check` off only for `--bench` (a **dry** bench test with LEDs or empty pipes), or
for `--mega-sim` without `--port` (the C++ simulator has no flow model). When it is off,
the controller logs a warning event ("NO-FLOW (DRY-PUMP) CHECK IS OFF … never use this
with water in the system"), and the start-up banner prints whether the check is ON or OFF.
Under systemd, `--bench` goes in `RAYYE_ARGS` and must be removed before water goes in
(`edge/deploy/edge.service.env.example`).

**Mega link handling**: `MegaLink.connect()`/`handshake()` waits for `EVT BOOT`, sends
`VERSION` and **refuses any Mega whose PROTO ≠ 2** (`ProtocolMismatch` → no outputs are
driven, retry every 60 s), then sends `ALLOFF` and waits for `STOPPING=0`. If the Mega
reboots (`EVT BOOT` / reboot detected), the Pi re-handshakes and restores its wanted outputs.

**Open:** [edge/edge/main.py](../edge/edge/main.py) – `Settings`, `Controller.tick`,
`_decide`, `_moisture`, `select_source`, `_track_flow`, `_no_flow`, `_handle_events`;
[edge/edge/mega_link.py](../edge/edge/mega_link.py) – `connect`, `handshake`, `keepalive`.

---

## 4. The hard interlocks – and why each exists

Defined once, as pure functions, in `interlocks.py` (`RULES`, `violations`,
`check_switch_on`):

| # | Rule | Why |
|---|---|---|
| 1 | **SV1 and SV2 never open together** | The water tank and the fertiliser tank must not mix or drain into each other through the shared pump inlet; the fertiliser dose would be uncontrolled. |
| 2 | **P1 only with exactly one source valve open** (SV1 *or* SV2) | With no source open, P1 sucks against a closed inlet (cavitation, runs dry). With two open, see rule 1. |
| 3 | **P1 only with MV1 open** | MV1 is right after P1. A closed MV1 means P1 is "dead-headed": it pushes against a closed valve, so pressure spikes and the pump overheats. |
| 4 | **P1 only with at least one zone valve open** (SV3 or SV4) | Same dead-heading reason: the water must have somewhere to go. |

**Where they are enforced (twice, on the Pi):**
1. **Before every switch-ON**: `_reconcile()` and `_cmd_set_actuator()` call
   `check_switch_on()`. It only reports *new* violations caused by switching that output
   on. Switching anything **off** is always allowed, because the controller always turns
   the pump off first.
2. **On every tick, against what the Mega reports**: `_check_interlocks()` runs
   `violations()` on the reported relay state. This catches a stuck relay, a wiring
   fault, or MV1 closing by itself. On a breach: `SET P1 0` at once, then **lockout**
   (which sends `ALLOFF`).

Extra guard: `_pump_allowed()` additionally requires that the run's *own* source and zone
valve are confirmed ON, not just any valid combination.

The **Mega does not enforce the interlocks** (DECISIONS 2026-11-30). It only switches;
the Pi decides. The Mega's own protections are the time-based ones in §7.

**Cloud manual tests** (`set_actuator`) are allowed only for SV1–SV4 and P2. **P1 and MV1
are refused**: they only run inside a zone run (`_cmd_set_actuator`).

The `interlock` simulation scenario (a stuck SV2 relay mid-run) shows P1 OFF + lockout:
`python -m edge.main --scenario interlock`.

**Open:** [edge/edge/interlocks.py](../edge/edge/interlocks.py) – `RULES`, `violations`,
`check_switch_on`; [edge/edge/main.py](../edge/edge/main.py) – `_check_interlocks`, `_reconcile`,
`_pump_allowed`, `_cmd_set_actuator`.

---

## 5. Lockout rules

A **lockout** means: a fault happened that a human should look at before water moves
again.

**What triggers it** (all call `Controller.set_lockout`):

| Trigger | Where in `main.py` |
|---|---|
| Interlock breach in the reported state | `_check_interlocks` |
| No flow 8 s after pump start | `_decide` (`running`) → `_no_flow` |
| Mega max-ON cap hit (`EVT MAXON` or `NAK MAXON`) | `_handle_events` |
| MV1 failed (did not reach open/closed in 30 s, or driver error) | `_decide` (`opening`, `stopping`), `MV1Control.poll` |
| Water path did not open within 35 s | `_decide` (`opening`) |
| 3 Mega reboots / link losses within 10 min (power or cable problem) | `_count_glitch` |
| Mega refused a `SET` for an unexpected reason (not `BUSY`/`MAXON`) | `_reconcile` |

**What a lockout does** (`set_lockout`): stores the reason in the edge SQLite settings
(`controller_lockout`), logs a critical event with `alert: actuator_failure` (so the
cloud raises a notification), stops any run, and sends `ALLOFF`, so the Mega shuts down in
the safe order. While locked out: reconcile sends no ON, `_inhibit()` blocks every run,
manual outputs are dropped, the P2 refill is blocked, and `water_zone`/`set_actuator`/`refill_tank`
commands are rejected.

**How it is cleared:** only by the cloud `reset_lockout` command (`execute_command`) or by
starting with `--reset-lockout`.

**Persistence across restarts** (`startup_lockout`, decided 2026-12-02): a stored lockout
is **kept** when the edge drives a real Mega (`--port`) or `SIMULATION_MODE=false`. A
crash-restart under systemd or a brown-out reboot must not wipe a "no flow / dry pump"
lockout. It is cleared automatically only in a pure simulation run (SIMULATION_MODE=true
and no `--port`), because every simulated run starts from a fresh simulated plant.

**Open:** [edge/edge/main.py](../edge/edge/main.py) – `set_lockout`, `reset_lockout`,
`startup_lockout`, `_count_glitch`.

---

## 6. Tank and refill rules

### Tank empty (protects P1 from running dry)
- **Default (simulated tanks):** the `tank_empty()` hook – level < 15 % or no reading =
  empty → blocks / stops P1.
- **With BLE sensors** (`--sensors ble`), `ble_sensors.install()` replaces that hook with
  `TankGuard.reason`. It adds **hysteresis**: a tank becomes empty below 15 % and stays
  empty until it is **above 25 %**, so a level hovering near 15 % can't start and stop P1
  over and over. No valid reading for 60 s, or none since start, counts as empty – an
  unknown level is treated as the unsafe case.

### P2 automatic refill (well → water tank), ON by default
`RefillLogic.wanted()` is a small state machine (numbers are *placeholders*, `RefillRule`):
- **Start** when the water tank is ≤ 25 %, not blocked, and not resting.
- **Stop** at ≥ 90 %, if the level reading goes missing, if auto refill is disabled, or if
  blocked.
- **Hard cap 300 s per refill**, then a **600 s rest**. The well has no level sensor, so a
  time cap is the only protection against pumping a dry well. Hitting the cap logs a
  warning ("well dry?").
- **No overlap with a zone run** (`allow_during_zone_run = False`): `refill_wanted()`
  blocks it during any run phase or a lockout. Automatic runs **wait** for a refill to
  finish (`_decide` idle branch). A cloud `water_zone` is not blocked: starting the run
  blocks the refill, which stops it. Reason: P1 and P2 never run together, and a run
  starting at ~16 % would otherwise cut the refill short and drain the tank again.
- `_decide` also forces P2 OFF during a lockout or a `stopping` phase.

### Manual refill – the `refill_tank` command
The app's tank screen ("Refill tank", `TankScreen` → `refillTank()`) sends `refill_tank`
with `duration_s` 1–300 s. On the Pi, `_cmd_refill_tank()` **rejects** it when: the
duration is missing or above the 300 s cap; auto refill is turned off (`--no-refill`);
there is a lockout, a PROTO mismatch, the Mega link is down or the Mega is mid-shutdown;
P2 is latched by the Mega's max-ON cap; a zone run is in progress; P2 is on as a manual
`set_actuator` output; P2 is in its post-cap rest ("well dry?"); there is no water-tank
reading; the tank is already ≥ 90 %; or the interlocks forbid P2. If a refill is already
running, it ACKs `done` ("already running").

Otherwise it starts the **same `RefillLogic` state** the automatic refill uses, so every
automatic stop rule still applies: 90 % full, missing level, zone run, lockout, and the
300 s cap followed by the 600 s rest. The commanded duration is an extra stop
("manual refill time up"). A duration of exactly 300 s is left to the cap itself, so the
cooldown rest also applies. As with `water_zone`, ACK `done` means **P2 started**, not
that the tank is full.

### `stop_all` hold-off
`_cmd_stop_all()` stops the zone run, any manual outputs **and any running refill**
(automatic or manual). It then **holds automatic watering (all zones) and the automatic
refill off for 15 min** (`Settings.stop_hold_s`), so nothing starts again by itself right
after the user pressed stop, even with a dry zone or a low tank (`_decide` starts no zone run;
`refill_wanted` blocks P2: "held after cloud stop_all (… s left)"). The hold is set on every
`stop_all`, even when nothing was running, and a second `stop_all` starts the 15 min again.
App commands (`water_zone`, `refill_tank`, `set_actuator`) are **still accepted** during the
hold – the user asked for them explicitly – and do not end it. The end time is stored in SQLite
(`stop_hold_until`), so a restart does not end the hold early; the journal logs its start and end.

**Why start at 25 %:** it is the same level the tank-empty rule needs to be exceeded
before P1 may use the tank again. So a refill always lifts an "empty" tank back into the
usable range instead of stopping inside the 15–25 % band.

Turn it off with `--no-refill`, or change it in the `refill` block of `data/ble_nodes.json`.

**Open:** [edge/edge/tank_rules.py](../edge/edge/tank_rules.py) – `TankRule`, `TankGuard.update`,
`TankGuard.reason`, `RefillRule`, `RefillLogic.wanted`; [edge/edge/main.py](../edge/edge/main.py) –
`tank_empty`, `refill_wanted`, `_decide`, `_cmd_refill_tank`, `_cmd_stop_all`, `_start_stop_hold`;
[backend/app/control.py](../backend/app/control.py) – `RefillTankArgs`, `MAX_REFILL_S`;
[app/lib/screens/tank_screen.dart](../app/lib/screens/tank_screen.dart) – `TankScreen`;
[api_irrigation_service.dart](../app/lib/services/irrigation/api_irrigation_service.dart) – `refillTank`.

---

## 7. Mega firmware: safe shutdown order and watchdogs

The Mega's job is to switch relays and to be safe **even if the Pi is dead or wrong**.

### Boot = everything OFF
`setup()` writes the OFF level to every relay pin **before** making it an output, so no
relay clicks on during start-up. It then calls `allOffNow()`, starts the flow-meter
interrupt, enables the hardware watchdog and prints `EVT BOOT <reason> FW=0.3.0 PROTO=2`,
so the Pi knows every output is off. Active-LOW is also the safer default: a floating
input on an optocoupled board stays OFF before `setup()` runs.

### Safe shutdown order (PROTO=2)
Used by `ALLOFF`, the link watchdog and the max-ON cap:
1. `startSafeShutdown()` – **pumps (P1, P2) OFF now**, set `stopping = true`.
2. `serviceShutdown()` (every `loop()`) – once every pump has been OFF for
   `PUMP_RUNDOWN_MS` = **1 s**, close the valves. `setOutput()` drops the **master supply
   relay** when the last output goes off ("load off first, then the supply").
3. While `stopping`, `SET x 1` is refused with `NAK BUSY`; `STATUS` reports `STOPPING=1`.
   It is non-blocking, so serial keeps working throughout.

**Why:** a pump must never push against closed valves (pressure spike, dead-heading). This
is also why a max-ON on a **single valve** shuts the **whole** system down: closing only
that valve under a running pump would cause exactly that. Bench result 2026-12-01:
`ALLOFF` → pump off +14 ms, valves + master off +1045 ms.

The Pi uses the same order for its own stops (`PUMP_RUNDOWN_S = 1.0` in `mega_link.py`).
While the Mega reports `STOPPING=1`, `_reconcile()` sends nothing.

### Link (communication) watchdog
`checkLinkWatchdog()`: if no **valid** command arrives for `LINK_TIMEOUT_MS` = **3 s** →
safe shutdown, `EVT WATCHDOG ALLOFF`, the `TRIPS` counter goes up, and the status LED
fast-blinks. It is armed only after the first valid command (state `LINK_WAIT` →
`LINK_OK`). Every well-formed command feeds it via `feedLinkWatchdog()` – even a `SET`
refused with `MAXON`/`BUSY`. The Pi pings every 0.8 s. **Why:** a crashed or unplugged Pi
must never leave water running. Bench: trip ~3.0 s after the last command, pump off
+10 ms, valves +1042 ms.

### Hardware (AVR) watchdog
`wdt_enable(WDTO_2S)` in `setup()`, `wdt_reset()` at the top of `loop()`. If the main loop
hangs for 2 s, the chip resets, and boot puts everything OFF. `captureResetFlags()` runs
in `.init3` (before the Arduino core): it saves the reset cause (reported as `WDT`,
`BROWNOUT`, …) and disables the watchdog at once, so a watchdog reset can't loop.
Caveat in `config.h`: a hardware reset or power loss drops everything **at once** – the
1 s pump-first order only applies while the firmware is running.

### Max-ON cap (last-resort timer)
`checkMaxOnTime()`: any output ON for 30 min (`VALVE_MAX_ON_MS`, `PUMP_MAX_ON_MS`) is
**latched**, `EVT MAXON <out>` is sent and the whole system safe-shuts down. A latched
output gets `NAK MAXON` until the Pi sends `SET x 0` or `ALLOFF`. **Why latched:** a Pi
that re-sends its wanted state every second must not defeat the cap. The Pi treats any
MAXON as a lockout, since its own 10 min limit should have stopped it first.

**Open:** [firmware/mega/rayye_mega/rayye_mega.ino](../firmware/mega/rayye_mega/rayye_mega.ino) – `setup`,
`loop`, `startSafeShutdown`, `serviceShutdown`, `setOutput`, `checkLinkWatchdog`,
`checkMaxOnTime`, `captureResetFlags`, `handleLine`;
[config.h](../firmware/mega/rayye_mega/config.h) – `PUMP_RUNDOWN_MS`, `LINK_TIMEOUT_MS`, max-ON constants;
protocol contract: [docs/SERIAL_PROTOCOL.md](SERIAL_PROTOCOL.md).

---

## 8. ESP32 / BLE sensor path

### On the node (one sketch for all boards)
- Build flags pick the identity: `RAYYE_ROLE=ROLE_SOIL|ROLE_TANKS`, `RAYYE_NODE=1..3`
  (esp32-1 Zone 1 soil, esp32-2 Zone 2 soil, esp32-3 both tanks; the spare is flashed as
  whichever node it replaces).
- Every 2 s (`SAMPLE_PERIOD_MS`) `loop()` calls `sample()`:
  - soil: `readSoil()` averages 16 ADC reads on ADC1 pins 32/33 (ADC2 is unusable with
    the radio on). A value at the rails (< 50 or > 4050) means a broken sensor → sent as
    invalid (`0xFFFF`).
  - tanks: `readTank()` takes the median of 5 ultrasonic pings, reading the two sensors one
    after the other so they never hear each other's echo. Outside 200–4500 mm (blind zone)
    or fewer than half the pings back → invalid.
- `publish()` puts an **11-byte payload** in a **non-connectable BLE advertisement**
  (manufacturer data, company id 0xFFFF): format, role, node, uint32 sequence number,
  two raw uint16 channels (`buildPayload`).
- The node sends **raw** values only; calibration and every decision stay on the Pi. The
  node drives no outputs, so a node fault can only make the Pi stop or not start.

### On the Pi
- `BleakNodeScanner` runs a BLE scan on its own thread and feeds each advert to
  `NodeCache.feed()`.
- `ble_protocol.decode()` checks the length, format, role and node number (other
  0xFFFF users are ignored). `feed()` drops unknown nodes and role mismatches, and
  **ignores a repeated sequence number**: the radio keeps advertising the last payload
  even if the node's loop hangs, so a repeat is not a new reading.
- `NodeCache.fresh()` uses a channel only while its last **valid** reading is less than
  60 s old. After that it reads as missing.
- `BleSensorSource` turns raw values into % with `SoilCal.pct()` (dry 2900 → 0 %, wet
  1300 → 100 %, *placeholder*) and `TankCal.pct()` (empty 600 mm → 0 %, full 250 mm →
  100 %, *placeholder*). These can be overridden in `data/ble_nodes.json` without
  reflashing.
- `install()` plugs this into the controller: it swaps the BLE soil/tank readings into
  `read_sensors()`, replaces `tank_empty` with `TankGuard.reason`, and sets the refill
  logic from the BLE config. Run with `python -m edge.main --sensors ble`.

**Consequence for safety:** a silent or broken node → missing soil readings (an automatic
run stops: "sensors not reporting") or a missing tank level (= empty → P1 blocked, refill
stops).

**Open:** [firmware/esp32/rayye_node/rayye_node.ino](../firmware/esp32/rayye_node/rayye_node.ino) –
`loop`, `readSoil`, `readTank`, `buildPayload`, `publish`;
[config.h](../firmware/esp32/rayye_node/config.h) – payload layout;
[edge/edge/ble_protocol.py](../edge/edge/ble_protocol.py) – `decode`;
[edge/edge/ble_sensors.py](../edge/edge/ble_sensors.py) – `NodeCache.feed`, `NodeCache.fresh`,
`BleSensorSource`, `install`, `BleakNodeScanner`;
[edge/edge/ble_config.py](../edge/edge/ble_config.py) – `SoilCal`, `TankCal`, `BleConfig`.

---

## 9. Honest status (in case you are asked "does it all run today?")

- Edge runs in **SIMULATION_MODE** only: `main()` refuses `SIMULATION_MODE=false` until
  the real MV1 driver exists. MV1 is simulated; sensors are simulated unless `--sensors ble`.
- Tested on real hardware: the Mega 0.3.0 on the real relay board (bench test 34/34,
  timed shutdown and watchdog checks), and edge runs against the real Mega from a laptop.
- Cloud command path verified end to end against alpha on 2026-12-01 (laptop standing in
  for the Pi).
- Not yet: edge on the Pi under systemd, ESP32 nodes flashed, real MV1, flow meter
  calibration.
- The old simulation-only `edge/edge/safety.py` (`SafetyController`) and its test
  `tests/check_safety.py` have been removed. All safety logic is now in `edge/edge/main.py`,
  `interlocks.py` and `tank_rules.py`, plus the Mega firmware.
- The no-flow (dry-pump) check is ON with a real Mega. Only a dry bench test uses
  `--bench` to turn it off.

---

## 10. Likely viva questions – short answers

1. **Why is the Pi the decision-maker and not the cloud?**
   Watering must keep working when the internet is down, and there must be one
   controller, not two fighting. The cloud only stores, relays and alerts.

2. **What happens if the Pi crashes in the middle of watering?**
   It stops pinging. After 3 s the Mega's link watchdog does a safe shutdown: pumps off,
   valves 1 s later, then the master relay. `EVT WATCHDOG ALLOFF`. (`checkLinkWatchdog`)

3. **What if the Mega itself hangs?**
   The AVR hardware watchdog (2 s) resets it, and boot puts every output OFF. The Pi sees
   `EVT BOOT WDT`, re-handshakes, and counts the reboot. Three in 10 min = lockout.

4. **Why turn the pump off before closing the valves?**
   A pump pushing against closed valves dead-heads: a pressure spike, and the pump
   overheats. So pumps go off first, then the valves close 1 s later. Both the Pi and
   the Mega use this order.

5. **Why are the interlocks on the Pi and not the Mega?**
   The Pi is the decision-maker and knows MV1's state, which the Mega doesn't see (MV1 is
   a Wi-Fi valve). The Mega keeps the simple, state-free protections: watchdogs, max-ON,
   shutdown order. The Pi checks interlocks before every switch-ON and also against what
   the Mega reports.

6. **Name the four hard interlocks.**
   SV1 and SV2 never together; P1 only with exactly one source valve, only with MV1 open,
   and only with at least one zone valve open.

7. **How do you stop a cloud command running twice?**
   The Pi stores the command id in SQLite before running it. A repeat only gets its stored
   result re-ACKed, and one that started but has no result is ACKed `failed`, never
   re-run. The cloud ACK is idempotent too.

8. **Why do commands expire?**
   TTL 10–600 s, default 120 s: a "water now" must not run an hour later when the Pi
   reconnects.

9. **Can the app switch the pump directly?**
   No. `set_actuator` refuses P1 and MV1 – they only run inside a zone run. A
   `water_zone` request still goes through lockout, tank, rain and interlock checks. A
   command can ask, it can't override.

10. **What is the difference between a stop and a lockout?**
    A stop is for conditions that clear by themselves (tank low, rain, link down, wet
    soil). A lockout is for faults that need a human (no flow, interlock breach, MAXON,
    MV1 failure, repeated reboots). It survives restarts on real hardware and needs
    `reset_lockout`.

11. **Why does the lockout survive a reboot?**
    A brown-out or crash-restart under systemd must not wipe a "pump running dry" fault
    and start pumping again. Only pure simulation clears it at start.

12. **How do you detect a dry-running pump?**
    Flow-meter pulses (counted by the Mega's interrupt) over a 5 s window. If P1 has been
    on for over 8 s with flow below 0.5 L/min → lockout.

13. **Why the 15 % / 25 % tank hysteresis, and why does the refill start at 25 %?**
    So a level hovering around 15 % can't start and stop P1 repeatedly. The refill starts
    at ≤ 25 %, the level a tank must exceed to be usable again, so a refill always brings
    an empty tank back into the usable range.

14. **The well has no level sensor – how do you protect P2?**
    A hard 300 s cap per refill, then a 600 s rest, and a warning event ("well dry?").
    A missing tank reading also stops it.

15. **Why do the ESP32 nodes broadcast raw values instead of connecting?**
    Broadcast adverts need no pairing or connection management, and the nodes stay
    simple. Raw values mean you can recalibrate on the Pi without reflashing. The sequence
    number lets the Pi tell a new reading from a repeated advert of a hung node. Stale
    data (> 60 s) counts as missing, which is the safe side.

**Bonus – "can the user refill the tank by hand, and what does Stop do to the refill?"**
`refill_tank` (1–300 s) starts P2 through the same refill logic, so it still stops at 90 %,
at the 300 s cap, on a missing level or a zone run, and is refused during a run or a
lockout. `stop_all` stops any refill and holds the *automatic* refill, and automatic
watering, off for 15 min, also across a restart. A manual `refill_tank` is still allowed
during that hold.

**Bonus – "what if you forget the dry-pump check is off?"** It is on by default, even
with a real Mega. Only `--bench` turns it off, and then the controller logs a warning event
and the start-up banner says "OFF".

**Bonus – "how do you know the Pi and Mega agree on the protocol?"** The Mega reports
`PROTO=2` in `EVT BOOT` and `VERSION`. The Pi refuses to drive outputs on any other
version (`MegaLink.handshake` → `ProtocolMismatch`).
