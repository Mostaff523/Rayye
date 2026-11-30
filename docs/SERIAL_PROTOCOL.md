# Rayye – Pi ↔ Mega serial protocol (PROTO=1)

_Finalised 2026-11-30 with Mega firmware 0.2.0. This is the contract between
`firmware/mega/rayye_mega/` and `edge/`. Change both sides together and bump `PROTO`._

The Mega only switches outputs. The Pi decides everything (DECISIONS.md).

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
| `SET <id> <output> 1` | `ACK <id> SV1=1` | Output ON (master relay first, 50 ms settle) |
| `SET <id> <output> 0` | `ACK <id> SV1=0` | Output OFF; clears that output's MAXON latch |
| `ALLOFF <id>` | `ACK <id> ALLOFF` | Everything OFF; clears every MAXON latch |
| `STATUS <id>` | `ACK <id> SV1=0 … UP=56789` (see §4) | Report only |
| `VERSION <id>` | `ACK <id> FW=0.2.0 PROTO=1 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW OUTPUTS=SV1,SV2,SV3,SV4,P1,P2` | Report only |

Outputs: `SV1 SV2 SV3 SV4 P1 P2`. `MASTER` is switched by the Mega itself and cannot be SET.
MV1 is the Tuya valve; the Pi drives it over Wi-Fi (`edge/mv1_tuya.py`), not through the Mega.

**Every well-formed command feeds the link watchdog**, including a `SET` refused with `MAXON`.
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
| `BADID` | No usable id – sent as `NAK - BADID` | Bug in edge – log |
| `TOOLONG` | Line over 64 chars – sent as `NAK - TOOLONG` | Bug in edge – log |

`EVT <name> …` – unsolicited, may arrive **between a command and its ACK**:

| Event | Meaning | Pi should |
|---|---|---|
| `EVT BOOT <reason> FW=0.2.0 PROTO=1` | Mega (re)started, everything OFF. `reason` = `POWERON RESET BROWNOUT WDT UNKNOWN` | Re-handshake (§6). Log `WDT`/`BROWNOUT` as alerts |
| `EVT WATCHDOG ALLOFF` | No well-formed command for > 3 s; everything OFF | Alert; re-send any SET still wanted |
| `EVT MAXON <output>` | Output was ON for its max time (30 min) and is now OFF + latched | Alert; `SET <output> 0` once handled |

`reason` is informational only: the Mega bootloader may clear the reset flags, so `UNKNOWN`
is normal. Do not build logic on it.

## 4. STATUS fields
`ACK <id> SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=0 MAXON=- FLOW=1234 UP=56789`

| Key | Meaning |
|---|---|
| `SV1`…`P2` | `1` = output ON |
| `MASTER` | Master supply-cut relay state (absent if `MASTER_ENABLED=false`) |
| `TRIPS` | Link-watchdog trips since boot. If it went up since the last STATUS, a trip happened even if the EVT line was lost |
| `MAXON` | Latched outputs as a comma list (`SV2,P1`), `-` when none |
| `FLOW` | Raw flow-meter pulses since boot (32-bit, wraps). Pulses per litre is TBD; the Pi converts |
| `UP` | ms since boot (32-bit, wraps after ~49 days). If it goes **down**, the Mega rebooted |

## 5. Timing and safety rules
| Rule | Value |
|---|---|
| Link watchdog | > 3000 ms without a well-formed command → everything OFF, `EVT WATCHDOG ALLOFF` once |
| Watchdog arming | Only after the first well-formed command; a Mega with no Pi just sits OFF |
| Pi keep-alive | Send something **every 1 s** (PING if nothing else) |
| Reply time | < 100 ms (worst case: SET that turns the master on, 50 ms settle) |
| Max ON | 30 min continuous per output (`VALVE_MAX_ON_MS`, `PUMP_MAX_ON_MS` in config.h) |
| Max-ON latch | After the cap, `SET x 1` gets `NAK <id> MAXON` until `SET x 0` or `ALLOFF`. Survives a watchdog trip; cleared by a reboot |
| Repeat SET | Idempotent; re-sending `SET x 1` does **not** restart the max-ON timer |
| After BOOT / WATCHDOG | Everything is OFF. The Mega restores nothing |

The latch exists so a Pi that re-sends its desired state every second (a reconcile loop) cannot
defeat the cap. The Pi's own run-time limits must stay well below 30 min.

## 6. What `edge/` must do
1. **Open** the port (115200, read timeout ~0.1 s). Wait up to 5 s for `EVT BOOT`.
   No BOOT (port was already open / reset suppressed)? Carry on – step 2 tells you anyway.
2. **Handshake:** send a bare `\n` (flushes any half line), then `VERSION`. Require `PROTO=1`;
   otherwise refuse to drive outputs and raise an alert. Log `FW` and the relay polarities.
3. **Sync:** `ALLOFF`, then `STATUS`. Remember `TRIPS` and `UP`.
4. **Run:** one writer at a time, **one command in flight**. Send, then read lines until the
   `ACK`/`NAK` with the same id; handle any `EVT` seen on the way. Timeout 500 ms.
5. **Keep-alive:** if nothing was sent for 1 s, send `PING`.
6. **Retry:** on timeout, re-send the same command once (all commands are idempotent). Two
   timeouts in a row → treat the link as down: alert, close and reopen the port (go to 1).
7. **Check:** `STATUS` every ~10 s and after every `EVT`. Compare with what the Pi wants;
   `UP` going down = reboot, `TRIPS` going up = watchdog trip – re-send wanted SETs.
8. **Stop:** on shutdown send `ALLOFF`. If the Pi dies without it, the Mega cuts everything
   after 3 s anyway.

Name mapping (the Pi decides, but record it here when known): `P1` = Pump 1 (TBD:
distribution or submersible), `P2` = Pump 2 (TBD). `edge/edge/simulator.py` currently uses
`distribution_pump` / `submersible_pump`.

## 7. Example session
```
<< EVT BOOT POWERON FW=0.2.0 PROTO=1
>> VERSION c1
<< ACK c1 FW=0.2.0 PROTO=1 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW OUTPUTS=SV1,SV2,SV3,SV4,P1,P2
>> ALLOFF c2
<< ACK c2 ALLOFF
>> SET c3 SV1 1
<< ACK c3 SV1=1
>> SET c4 P1 1
<< ACK c4 P1=1
>> PING c5
<< ACK c5 PONG
>> STATUS c6
<< ACK c6 SV1=1 SV2=0 SV3=0 SV4=0 P1=1 P2=0 MASTER=1 TRIPS=0 MAXON=- FLOW=212 UP=8431
   … Pi goes silent …
<< EVT WATCHDOG ALLOFF
```

## Changes
| PROTO | Firmware | Change |
|---|---|---|
| 1 | 0.2.0 | First frozen version. Added `PROTO`, `FW=` in BOOT/VERSION, `OUTPUTS=`, `MASTER=` polarity, `TRIPS` (replaces `LINK`, which always read OK), MAXON latch + `NAK MAXON` |
| – | 0.1.0 | Draft (README only) |
