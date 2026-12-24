# Rayye – Arduino Mega firmware

The Mega only switches outputs. The Pi decides everything (docs/DECISIONS.md).

| Path | What |
|---|---|
| `rayye_mega/rayye_mega.ino` | The firmware (open this folder in the Arduino IDE, board "Arduino Mega or Mega 2560") |
| `rayye_mega/config.h` | Pins, relay polarity, timeouts. **Everything wiring-related is here.** |
| `bench.py` | PC/Pi console for bench tests: keeps the link alive and adds command IDs |
| `tools/bench_test.py` | Automated bench check against the real board (LEDs or relays wired) |
| `host_test/` | Protocol test + Mega simulator that run on a PC with g++ (no board needed) |
| `mega_watchdog_reference.ino` | Original reference sketch, kept for comparison |

## Open items (must be confirmed before driving real valves/pumps)
- **Relay polarity** – `RELAY6_ACTIVE_LOW` and `MASTER_ACTIVE_LOW` in `config.h` default to
  `true` (active-LOW, as HARDWARE.md expects). The 6-ch board is **confirmed active-LOW
  (2026-12-01)**; the 1-ch master board is still **not verified**. Test: power the relay
  board, tie one IN pin to GND. Relay clicks → active-LOW (keep `true`).
  If the board turns out active-HIGH, also add a 10 kΩ pull-down on each IN pin, because the
  Mega's pins float for ~1–2 s while the bootloader runs.
- **Valve / pump voltages and currents** – unknown. Needed to size the supplies and check the
  pump current against the relay contact rating.
- **Pin map** – taken from HARDWARE.md "Output map (proposed 2026-11-30)": SV1 = D22, SV2 = D23, SV3 = D25, SV4 = D24,
  P1 = D26, P2 = D27, master = D28, flow meter = D2. Confirm when wired.
- **Max ON time** – 30 min hard cap per output (`VALVE_MAX_ON_MS`, `PUMP_MAX_ON_MS`). Tune later.

## Serial protocol
**The protocol is specified in [docs/SERIAL_PROTOCOL.md](../../docs/SERIAL_PROTOCOL.md) (PROTO=2).**
That file is the contract with `edge/`; keep it and the firmware in step and bump
`PROTOCOL_VERSION` in `config.h` on any change the Pi must know about.

Quick reference: `PING`, `SET <out> <0|1>`, `ALLOFF`, `STATUS`, `VERSION`, each as
`<CMD> <id> [args]` → `ACK <id> …` / `NAK <id> <reason>`; events `EVT BOOT`, `EVT WATCHDOG ALLOFF`,
`EVT MAXON <out>`, `EVT NOZONE P1`. Outputs `SV1 SV2 SV3 SV4 P1 P2`.

## Safety behaviour
1. **Boot:** every output pin is written OFF before it is made an output; master relay OFF.
2. **Link watchdog:** 3 s without a valid command → safe shutdown (6.), LED blinks fast.
   It only arms after the first valid command, so a Mega with no Pi just sits with everything OFF.
3. **Hardware watchdog (2 s):** if the firmware hangs, the Mega resets → boot state (all OFF).
   Very old Mega bootloaders loop forever after a watchdog reset; if that happens set
   `HW_WATCHDOG_ENABLED = false` and note it.
4. **Master supply cut (D28):** ON only while at least one output is ON. Switching on: master
   first, 50 ms settle, then the load. Switching off: load first, then master.
5. **Max ON time:** last-resort cap per output (30 min). That output is latched
   (`SET x 1` gets `NAK <id> MAXON` until `SET x 0` or `ALLOFF`) and the whole system does a
   safe shutdown (6.).
6. **Safe shutdown order** (`ALLOFF`, link watchdog, max-ON): P1 + P2 OFF → wait
   `PUMP_RUNDOWN_MS` (1 s, from the last pump stop) → SV1–SV4 OFF → master OFF. Non-blocking;
   during the wait `STATUS` shows `STOPPING=1` and `SET x 1` gets `NAK <id> BUSY`.
   A hardware-watchdog reset or power loss still drops everything at once.
7. **Zone interlock (0.4.0):** P1 can only be ON while SV3 or SV4 is ON. `SET P1 1` with both OFF gets
   `NAK <id> NOZONE`. `SET` of the last open zone valve to 0 while P1 is ON switches P1 OFF first, then the
   valve straight after (no 1 s wait), and sends `EVT NOZONE P1`. Which outputs are zone valves and which
   need one is set in the `OUTPUTS` table in `config.h`.

Status LED (D13 "L"): slow 1 Hz blink = link OK; fast 5 Hz blink = waiting for the Pi or link lost.

## Bench test with LEDs (Week 1)
Wiring to mimic an **active-LOW** relay input (so `config.h` stays unchanged):
`5V → 330 Ω → LED anode, LED cathode → Mega pin`. The LED lights when the pin goes LOW (= ON).
Do this for D22–D28 (D28 = master).

1. Upload `rayye_mega`. Close the Arduino IDE Serial Monitor.
2. `pip install pyserial`, then `python bench.py COM5` (your port).
3. Expect `<< EVT BOOT ... FW=0.4.0 PROTO=2` and all 7 LEDs OFF. On-board L LED blinks fast, then slowly
   once pings start.
4. `SET SV1 1` → SV1 LED and master LED ON. `SET SV1 0` → both OFF.
5. `SET SV2 1`, `SET P1 1` → `NAK ... NOZONE`, P1 LED stays OFF. `SET SV3 1`, `SET P1 1` → P1 on.
   `SET SV2 0` → SV2 off, P1 and master stay on. `SET SV3 0` → `EVT NOZONE P1`, P1, SV3 and master OFF.
6. `SET SV2 1`, `SET SV3 1`, `SET P1 1`, then `ALLOFF` → P1 LED OFF at once, SV2, SV3 and master LEDs OFF about 1 s
   later (safe shutdown order). `SET P1 1` straight after `ALLOFF` → `NAK ... BUSY`.
7. `SET SV1 1`, `SET P2 1`, then `pause` → within ~3 s: `EVT WATCHDOG ALLOFF`, P2 LED OFF,
   SV1 + master LEDs OFF 1 s later, L LED fast.
   `resume`, `STATUS` → all 0, `TRIPS=1`.
8. Error handling: `SET SV9 1` → `NAK ... BADOUT`; `SET SV1 5` → `NAK ... BADVAL`.
9. Unplug/replug USB with an output ON → it comes back OFF with `EVT BOOT`.
10. Optional flow check: tap D2 to GND a few times, `STATUS` → `FLOW` increases.

## Compile (no board)
arduino-cli is installed per-user at `%LOCALAPPDATA%\Programs\arduino-cli\arduino-cli.exe` (not on PATH; core `arduino:avr`).
From the repo root:
```
arduino-cli compile --fqbn arduino:avr:mega:cpu=atmega2560 --warnings all firmware/mega/rayye_mega
```
Upload later with `arduino-cli upload -p COM5 --fqbn arduino:avr:mega:cpu=atmega2560 firmware/mega/rayye_mega`.

## Host test (no board)
Needs a PC g++ (installed with winget: `BrechtSanders.WinLibs.POSIX.UCRT`).
```
cd firmware/mega/host_test
g++ -std=c++17 -Wall -Wextra -Istubs -I../rayye_mega -x c++ test_protocol.cpp -o test_protocol
./test_protocol
```
It checks every rule in docs/SERIAL_PROTOCOL.md (boot state, each command, every NAK, master
relay order, link-watchdog boundary, max-ON cap and latch, zone interlock) against stubbed Arduino functions.
It does not replace the LED bench test.

## Mega simulator (no board)
`host_test/mega_sim.cpp` is the same firmware with a real-time clock and the serial port on
stdin/stdout, so `edge/` code can be developed and tested against the real protocol logic:
```
cd firmware/mega/host_test
g++ -std=c++17 -Wall -Istubs -I../rayye_mega -x c++ mega_sim.cpp -o mega_sim -static
./mega_sim
```
Type commands (`PING a1`, `SET a2 SV1 1`, …); stay silent for 3 s to see the watchdog.
From Python, start it with `subprocess.Popen(..., stdin=PIPE, stdout=PIPE)` and talk lines.
