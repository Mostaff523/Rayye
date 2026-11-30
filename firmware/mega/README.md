# Rayye – Arduino Mega firmware

The Mega only switches outputs. The Pi decides everything (docs/DECISIONS.md).

| Path | What |
|---|---|
| `rayye_mega/rayye_mega.ino` | The firmware (open this folder in the Arduino IDE, board "Arduino Mega or Mega 2560") |
| `rayye_mega/config.h` | Pins, relay polarity, timeouts. **Everything wiring-related is here.** |
| `bench.py` | PC/Pi console for bench tests: keeps the link alive and adds command IDs |
| `host_test/` | Protocol test that runs on a PC with g++ (no board needed) |
| `mega_watchdog_reference.ino` | Original reference sketch, kept for comparison |

## Open items (must be confirmed before driving real valves/pumps)
- **Relay polarity** – `RELAY6_ACTIVE_LOW` and `MASTER_ACTIVE_LOW` in `config.h` default to
  `true` (active-LOW, as HARDWARE.md expects) but are **not verified**. Test: power the relay
  board, tie one IN pin to GND. Relay clicks → active-LOW (keep `true`).
  If the board turns out active-HIGH, also add a 10 kΩ pull-down on each IN pin, because the
  Mega's pins float for ~1–2 s while the bootloader runs.
- **Valve / pump voltages and currents** – unknown. Needed to size the supplies and check the
  pump current against the relay contact rating.
- **Pin map** – taken from HARDWARE.md "Output map (proposed 2026-11-30)": SV1–SV4 = D22–D25,
  P1 = D26, P2 = D27, master = D28, flow meter = D2. Confirm when wired.
- **Max ON time** – 30 min hard cap per output (`VALVE_MAX_ON_MS`, `PUMP_MAX_ON_MS`). Tune later.

## Serial protocol (115200 baud, lines end in `\n`, `\r` ignored)

Every command from the Pi is `<COMMAND> <id> [args]`. The `id` is 1–16 characters of
`A–Z a–z 0–9 - _`. Commands and output names are case-insensitive.

| Pi → Mega | Mega → Pi |
|---|---|
| `PING <id>` | `ACK <id> PONG` |
| `SET <id> <output> <0\|1>` | `ACK <id> SV1=1` |
| `ALLOFF <id>` | `ACK <id> ALLOFF` |
| `STATUS <id>` | `ACK <id> SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 LINK=OK FLOW=1234 UP=56789` |
| `VERSION <id>` | `ACK <id> rayye-mega 0.1.0 RELAY6=ACTIVE_LOW` |

Outputs: `SV1 SV2 SV3 SV4 P1 P2`. MV1 is the Tuya valve and is switched by the Pi over Wi-Fi.
`MASTER` cannot be set directly (see below). `FLOW` is the raw pulse count since boot
(pulses per litre is still TBD, so the Pi converts). `UP` is milliseconds since boot.

Errors: `NAK <id> <reason>` with `BADCMD`, `BADOUT`, `BADVAL`, `BADARGS`, or
`NAK - BADID` / `NAK - TOOLONG` when there is no usable id.

Unsolicited events from the Mega:
| Event | Meaning |
|---|---|
| `EVT BOOT <POWERON\|RESET\|BROWNOUT\|WDT\|UNKNOWN> <version>` | Mega (re)started; all outputs are OFF |
| `EVT WATCHDOG ALLOFF` | No valid command from the Pi for 3 s; everything switched OFF |
| `EVT MAXON <output>` | An output hit its max ON time and was switched OFF |

### Rules for the Pi side (`edge/`)
- Send `PING` (or any command) **at least every 1 s**. Every ACKed command feeds the watchdog.
- Opening the USB port resets the Mega. Wait for `EVT BOOT` before sending.
- After `EVT BOOT` or `EVT WATCHDOG`, every output is OFF. The Mega does not restore anything;
  the Pi must re-send `SET` if it still wants water running.
- `SET` is idempotent, so the Pi can safely re-send it if an ACK is lost.
- Re-sending `SET x 1` does **not** restart the max-ON timer.

## Safety behaviour
1. **Boot:** every output pin is written OFF before it is made an output; master relay OFF.
2. **Link watchdog:** 3 s without a valid command → all OFF + master OFF, LED blinks fast.
   It only arms after the first valid command, so a Mega with no Pi just sits with everything OFF.
3. **Hardware watchdog (2 s):** if the firmware hangs, the Mega resets → boot state (all OFF).
   Very old Mega bootloaders loop forever after a watchdog reset; if that happens set
   `HW_WATCHDOG_ENABLED = false` and note it.
4. **Master supply cut (D28):** ON only while at least one output is ON. Switching on: master
   first, 50 ms settle, then the load. Switching off: load first, then master.
5. **Max ON time:** last-resort cap per output.

Status LED (D13 "L"): slow 1 Hz blink = link OK; fast 5 Hz blink = waiting for the Pi or link lost.

## Bench test with LEDs (Week 1)
Wiring to mimic an **active-LOW** relay input (so `config.h` stays unchanged):
`5V → 330 Ω → LED anode, LED cathode → Mega pin`. The LED lights when the pin goes LOW (= ON).
Do this for D22–D28 (D28 = master).

1. Upload `rayye_mega`. Close the Arduino IDE Serial Monitor.
2. `pip install pyserial`, then `python bench.py COM5` (your port).
3. Expect `<< EVT BOOT ... 0.1.0` and all 7 LEDs OFF. On-board L LED blinks fast, then slowly
   once pings start.
4. `SET SV1 1` → SV1 LED and master LED ON. `SET SV1 0` → both OFF.
5. `SET SV2 1`, `SET P1 1` → both on, master on. `SET SV2 0` → master stays on (P1 still on).
6. `ALLOFF` → everything OFF.
7. `SET P2 1`, then `pause` → within ~3 s: `EVT WATCHDOG ALLOFF`, all LEDs OFF, L LED fast.
   `resume`, `STATUS` → `LINK=OK`, all 0.
8. Error handling: `SET SV9 1` → `NAK ... BADOUT`; `SET SV1 5` → `NAK ... BADVAL`.
9. Unplug/replug USB with an output ON → it comes back OFF with `EVT BOOT`.
10. Optional flow check: tap D2 to GND a few times, `STATUS` → `FLOW` increases.

## Host test (no board)
```
cd firmware/mega/host_test
g++ -std=c++17 -Wall -Istubs -I../rayye_mega -x c++ test_protocol.cpp -o test_protocol
./test_protocol
```
It runs boot state, every command, the NAKs, the link watchdog, and the max-ON cap against
stubbed Arduino functions. It does not replace the LED bench test.
