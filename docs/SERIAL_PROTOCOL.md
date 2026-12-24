# Rayye – Pi ↔ Mega serial protocol (PROTO=2)

_Finalised 2026-11-30 (PROTO=1); PROTO=2 on 2026-12-01 with Mega firmware 0.3.0 adds the safe
shutdown order (§5). Firmware 0.4.0 (2026-12-24) adds the zone interlock, still PROTO=2. This is the contract between
`firmware/mega/rayye_mega/` and `edge/`. Change both sides together and bump `PROTO`._

The Mega only switches outputs. The Pi decides everything (DECISIONS.md). One rule is also enforced
on the Mega as a backstop: P1 needs an open zone valve (§5, zone interlock).

## 1. Link
- USB serial, **115200 baud, 8N1**. ASCII lines ending in `\n` (`\r` is ignored).
- Max line length from the Pi: **64 characters** (without `\n`).
- Opening the port **resets the Mega** (DTR). Expect `EVT BOOT` 1–2 s later.
- Fields are separated by one or more spaces. Commands and output names are case-insensitive;
  the Mega always replies in upper case.

## 2. Commands (Pi → Mega)
Every command is `<COMMAND> <id> [args]`.
`id` = 1–16 characters of `A–Z a–z 0–9 - _`. The Mega echoes it back; it does not check for
uniqueness. Use a counter (e.g. `c1`, `c2`, …).

| Command | Reply on success | Effect |
|---|---|---|
| `PING <id>` | `ACK <id> PONG` | Feeds the link watchdog |
| `SET <id> <output> 1` | `ACK <id> SV1=1` | Output ON (master relay first, 50 ms settle). Refused with `BUSY` during a safe shutdown, and for P1 with `NOZONE` while SV3 and SV4 are both OFF |
| `SET <id> <output> 0` | `ACK <id> SV1=0` | Output OFF at once; clears that output's MAXON latch. Always accepted. If it closes the last open zone valve while P1 is ON, P1 goes OFF first (`EVT NOZONE P1`) |
| `ALLOFF <id>` | `ACK <id> ALLOFF` | **Safe shutdown** (§5): pumps OFF now, valves + master up to 1 s later. ACKed at once. Clears every MAXON latch |
| `STATUS <id>` | `ACK <id> SV1=0 … UP=56789` (see §4) | Report only |
| `VERSION <id>` | `ACK <id> FW=0.4.0 PROTO=2 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW OUTPUTS=SV1,SV2,SV3,SV4,P1,P2` | Report only |

Outputs: `SV1 SV2 SV3 SV4 P1 P2`. `MASTER` is switched by the Mega itself and cannot be SET.
MV1 is the Tuya valve; the Pi drives it over Wi-Fi (`edge/mv1_tuya.py`), not through the Mega.

**Every well-formed command feeds the link watchdog**, including a `SET` refused with `MAXON`, `BUSY` or `NOZONE`.
NAKs for malformed lines (`BADCMD BADOUT BADVAL BADARGS BADID TOOLONG`) do **not** feed it.

## 3. Replies (Mega → Pi)
Every line the Mega sends starts with `ACK`, `NAK` or `EVT`. **Ignore any other line**
(bootloader noise right after a reset is possible).

`ACK <id> <payload>` – payload tokens are `KEY=VALUE` or a bare word. Parse STATUS/VERSION
as a set of `KEY=VALUE` pairs, never by position; new keys may be added in a later PROTO.

`NAK <id> <reason>`:

| Reason | Meaning | Pi should |
|---|---|---|
| `BADCMD` | Unknown command | Bug in edge – log |
| `BADOUT` | Unknown output name (or `MASTER`) | Bug in edge – log |
| `BADVAL` | Value not `0` or `1` | Bug in edge – log |
| `BADARGS` | Missing or extra arguments | Bug in edge – log |
| `MAXON` | `SET x 1` refused: x hit its max-ON cap (§5) | Alert; do not retry until `SET x 0` |
| `BUSY` | `SET x 1` refused: a safe shutdown is in progress (`STOPPING=1`) | Wait for `STOPPING=0` (≤ 1 s), then decide again |
| `NOZONE` | `SET P1 1` refused: SV3 and SV4 are both OFF (§5). Checked after `MAXON` and `BUSY` | The Pi's view of the valves is wrong: alert, read `STATUS`, open a zone valve before trying again |
| `BADID` | No usable id – sent as `NAK - BADID` | Bug in edge – log |
| `TOOLONG` | Line over 64 chars – sent as `NAK - TOOLONG` | Bug in edge – log |

`EVT <name> …` – unsolicited, may arrive **between a command and its ACK**:

| Event | Meaning | Pi should |
|---|---|---|
| `EVT BOOT <reason> FW=0.4.0 PROTO=2` | Mega (re)started, everything OFF. `reason` = `POWERON RESET BROWNOUT WDT UNKNOWN` | Re-handshake (§6). Log `WDT`/`BROWNOUT` as alerts |
| `EVT WATCHDOG ALLOFF` | No well-formed command for > 3 s; safe shutdown started | Alert; once `STOPPING=0`, re-send any SET still wanted |
| `EVT MAXON <output>` | Output was ON for its max time (30 min): it is latched and the **whole system** shuts down in safe order | Alert; `SET <output> 0` once handled |
| `EVT NOZONE P1` | A `SET` closed the last open zone valve while P1 was ON: P1 was switched OFF first, then the valve. Sent before that SET's `ACK`. Nothing is latched | Alert, read `STATUS`; the Pi should have stopped P1 itself |

`reason` is informational only: the Mega bootloader may clear the reset flags, so `UNKNOWN`
is normal. Do not build logic on it.

## 4. STATUS fields
`ACK <id> SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=0 MAXON=- STOPPING=0 FLOW=1234 UP=56789`

| Key | Meaning |
|---|---|
| `SV1`…`P2` | `1` = output ON |
| `MASTER` | Master supply-cut relay state (absent if `MASTER_ENABLED=false`) |
| `TRIPS` | Link-watchdog trips since boot. If it went up since the last STATUS, a trip happened even if the EVT line was lost |
| `MAXON` | Latched outputs as a comma list (`SV2,P1`), `-` when none |
| `STOPPING` | `1` while a safe shutdown waits for the pumps to run down (valves still open) |
| `FLOW` | Raw flow-meter pulses since boot (32-bit, wraps). Pulses per litre is TBD; the Pi converts |
| `UP` | ms since boot (32-bit, wraps after ~49 days). If it goes **down**, the Mega rebooted |

## 5. Timing and safety rules
| Rule | Value |
|---|---|
| Safe shutdown | Used by `ALLOFF`, the link watchdog and the max-ON cap: **P1, P2 OFF → wait 1 s → SV1–SV4 OFF → master OFF**. The 1 s counts from the last pump stop, so if no pump ran in the last second the valves close at once. Non-blocking: serial keeps working (`STOPPING=1`) |
| Not covered | Hardware-watchdog reset, power loss, E-stop: everything drops at once (no firmware running) |
| Link watchdog | > 3000 ms without a well-formed command → safe shutdown, `EVT WATCHDOG ALLOFF` once |
| Watchdog arming | Only after the first well-formed command; a Mega with no Pi just sits OFF |
| Pi keep-alive | Send something **every 1 s** (PING if nothing else) |
| Reply time | < 100 ms (worst case: SET that turns the master on, 50 ms settle) |
| Max ON | 30 min continuous per output (`VALVE_MAX_ON_MS`, `PUMP_MAX_ON_MS` in config.h) → that output is latched and the whole system does a safe shutdown |
| Max-ON latch | After the cap, `SET x 1` gets `NAK <id> MAXON` until `SET x 0` or `ALLOFF`. Survives a watchdog trip; cleared by a reboot |
| Repeat SET | Idempotent; re-sending `SET x 1` does **not** restart the max-ON timer |
| After BOOT / WATCHDOG | Everything is OFF (after the run-down). The Mega restores nothing |
| Zone interlock (0.4.0) | P1 can only be ON while SV3 or SV4 is ON. `SET P1 1` with both OFF → `NAK <id> NOZONE`. `SET` of the last open zone valve to 0 while P1 is ON → P1 OFF, `EVT NOZONE P1`, valve OFF **straight after** (no 1 s run-down), `ACK`. Any other output stays as it is; P2 is not affected. Safe shutdowns are unchanged and never send `NOZONE` |
| Normal operation | Apart from the zone interlock the Mega does **not** enforce pump/valve order for single `SET` commands: when the Pi closes valves itself it must stop the pumps first and wait 1 s |

The latch exists so a Pi that re-sends its desired state every second (a reconcile loop) cannot
defeat the cap. The Pi's own run-time limits must stay well below 30 min.

## 6. What `edge/` must do
1. **Open** the port (115200, read timeout ~0.1 s). Wait up to 5 s for `EVT BOOT`.
   No BOOT (port was already open / reset suppressed)? Carry on – step 2 tells you anyway.
2. **Handshake:** send a bare `\n` (flushes any half line), then `VERSION`. Require `PROTO=2`;
   otherwise refuse to drive outputs and raise an alert. Log `FW` and the relay polarities.
3. **Sync:** `ALLOFF`, then `STATUS` until `STOPPING=0` (≤ 1 s). Remember `TRIPS` and `UP`.
4. **Run:** one writer at a time, **one command in flight**. Send, then read lines until the
   `ACK`/`NAK` with the same id; handle any `EVT` seen on the way. Timeout 500 ms.
5. **Keep-alive:** if nothing was sent for 1 s, send `PING`.
6. **Retry:** on timeout, re-send the same command once (all commands are idempotent). Two
   timeouts in a row → treat the link as down: alert, close and reopen the port (go to 1).
7. **Check:** `STATUS` every ~10 s and after every `EVT`. Compare with what the Pi wants;
   `UP` going down = reboot, `TRIPS` going up = watchdog trip – re-send wanted SETs.
8. **Stop:** on shutdown send `ALLOFF` (the Mega does the safe order). If the Pi dies without
   it, the Mega starts the same safe shutdown after 3 s anyway.
9. **Own sequencing:** to end a watering run without `ALLOFF`, `SET` the pumps to 0 first, wait
   1 s, then `SET` the valves to 0 (same order as the Mega's safe shutdown).

Name mapping (the Pi decides; full layout and interlocks in HARDWARE.md): `SV1` = water tank
outlet, `SV2` = fertigation tank outlet, `SV3` = Zone 1, `SV4` = Zone 2, `P1` = centrifugal main
pump, `P2` = submersible well pump refilling the water tank (assumption). The protocol does not
change: the interlocks live on the Pi (`edge/edge/interlocks.py`); the Mega
repeats only the zone rule for P1 (§5).

## 7. Example session
```
<< EVT BOOT POWERON FW=0.4.0 PROTO=2
>> VERSION c1
<< ACK c1 FW=0.4.0 PROTO=2 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW OUTPUTS=SV1,SV2,SV3,SV4,P1,P2
>> ALLOFF c2
<< ACK c2 ALLOFF
>> SET c3 SV1 1
<< ACK c3 SV1=1
>> SET c4 P1 1
<< NAK c4 NOZONE                  (SV3 and SV4 are both OFF)
>> SET c5 SV3 1
<< ACK c5 SV3=1
>> SET c6 P1 1
<< ACK c6 P1=1
>> PING c7
<< ACK c7 PONG
>> STATUS c8
<< ACK c8 SV1=1 SV2=0 SV3=1 SV4=0 P1=1 P2=0 MASTER=1 TRIPS=0 MAXON=- STOPPING=0 FLOW=212 UP=8431
>> ALLOFF c9
<< ACK c9 ALLOFF                  (P1 OFF now; SV1, SV3 + master OFF 1 s later)
>> SET c10 P1 1
<< NAK c10 BUSY
   … 1 s later …
>> STATUS c11
<< ACK c11 SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=0 MAXON=- STOPPING=0 FLOW=230 UP=9502
   … Pi goes silent …
<< EVT WATCHDOG ALLOFF
```

## Changes
| PROTO | Firmware | Change |
|---|---|---|
| 2 | 0.4.0 | Zone interlock for P1: new `NAK NOZONE` and `EVT NOZONE P1`. PROTO stays 2: message formats are unchanged, and `edge/` handles both through its generic NAK / EVT paths (a refused `SET P1 1` → lockout, the event → warning + `STATUS`) |
| 2 | 0.3.0 | Safe shutdown order for `ALLOFF`, link watchdog and max-ON (pumps → 1 s → valves → master). Max-ON on any output now shuts the whole system down. New `NAK BUSY`, STATUS `STOPPING` |
| 1 | 0.2.0 | First frozen version. Added `PROTO`, `FW=` in BOOT/VERSION, `OUTPUTS=`, `MASTER=` polarity, `TRIPS` (replaces `LINK`, which always read OK), MAXON latch + `NAK MAXON` |
| – | 0.1.0 | Draft (README only) |
