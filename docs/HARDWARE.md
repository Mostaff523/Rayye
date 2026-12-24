# Rayye – Hardware

_Fill in the TBDs; firmware and `edge/main.py` depend on them._

## Controllers
| Device | Details |
|---|---|
| Raspberry Pi 4 | hostname `rayyeport`, user `mostaff523`, code in `~/rayye` |
| Arduino Mega | relay driver, USB serial to the Pi |
| ESP32 nodes | 2 + 1 spare (final layout 2026-12-21): esp32-1 (ALL 4 soil sensors, both zones), esp32-3 (water + fert tank level); esp32-2 is retired; BLE advert, the Pi only listens. Sketch `firmware/esp32/rayye_node`, built with esp32 Arduino core 4.0.0 (>= 4.0 required). Wiring: see "ESP32 node wiring" below |

## Relay boards
| Board | Use | Logic | Notes |
|---|---|---|---|
| 6-ch 5 V, optocoupled | SV1–SV4, P1, P2 | **active-LOW (confirmed 2026-12-01)** | remove JD-VCC jumper, coils on separate 5 V supply |
| 1-ch 5 V | **P2 refill pump** (no master relay: decided 2026-12-22) | assumed active-LOW (clicks from the app; idle state not reported) | on Mega D27 |

## Hydraulic layout (confirmed by Mostafa 2026-11-30)
```
 water tank ──SV1──┐
                   ├──► P1 (centrifugal main pump) ──► flow meter ──────────┬──SV3──► Zone 1
 fert. tank ──SV2──┘                                                        └──SV4──► Zone 2

 simulated well ──► P2 (submersible) ──► water tank        (P2 role: assumption – confirm)
```
Fertigation: the trigger is TBD; the source (SV1 or SV2) is chosen manually or by a schedule
for now (`python -m edge.main --source water|fert|schedule`).

MV1 (Tuya motorised valve) was removed from the design on 2026-12-24: it stays in the line, unpowered and open, or is taken out.

## Hard interlocks (enforced by the Pi, `edge/edge/interlocks.py`)
| # | Rule |
|---|---|
| 1 | SV1 (water tank) and SV2 (fertigation tank) are **never open together** |
| 2 | P1 runs only with **exactly one** source valve open (SV1 or SV2) |
| 3 | _Removed 2026-12-24 with MV1_ |
| 4 | P1 runs only with **at least one zone valve** open (SV3 or SV4) |
| – | Further interlocks: TBD |

Tank rules (edge, not hard interlocks; placeholder numbers in `edge/edge/tank_rules.py`):
- **Tank empty → no P1** from that tank: below 15 %, and once empty until above 25 % (15/25 % hysteresis);
  60 s without a valid reading (or none since start) also counts as empty. (BLE tanks; simulated tanks: < 15 %.)
- **P2 auto refill** (on by default): water tank at or below 25 % → P2 until 90 %, hard cap 300 s per refill
  (the well has no level sensor), then 600 s rest; never overlaps a zone run (configurable). Starting at 25 %
  lifts an "empty" tank back above the 25 % P1 recovery level.

The Pi checks every `SET x 1` against these before sending it, and checks the state the Mega
reports every tick. A breach (stuck relay, wiring fault) → P1 OFF + lockout. A relay the Pi
did not command is only seen through STATUS, so detection takes up to ~1.2 s while pumping.
The Mega also enforces **rule 4** itself since firmware 0.4.0 (written 2026-12-24, on the board (the Pi reported FW=0.4.0 on 2026-12-24); `bench_test.py` not yet run on it): `SET P1 1` with SV3 and SV4
both off is refused (`NAK NOZONE`), and closing the last open zone valve switches P1 off first (`EVT NOZONE P1`). Rules 1-2 are
enforced by the Pi only. See SERIAL_PROTOCOL.md §5.

Start order: SV1/SV2 + SV3/SV4 ON → P1 ON, **at least 3 s after the last valve ON command** (`Settings.p1_lead_s`, decided 2026-12-18). This holds for every P1 start (automatic
run, `water_zone`, restore after a Mega reboot / watchdog trip). A stop during those 3 s means P1 never starts. P2 has no
valves and starts at once. Stop: P1 + P2 OFF → 1 s → valves OFF – the same order the Mega uses for its own safe shutdown (PROTO=2: ALLOFF, link
watchdog, max-ON). Power loss / E-stop / hardware-watchdog reset still drop everything at once.

## Output map (wired and click-tested 2026-12-22: each output from the phone app, reported by Mostafa; no loads, pumps unpowered)
| Output | Role | Type | Mega pin | Relay | Notes |
|---|---|---|---|---|---|
| SV1 | water tank outlet → P1 | solenoid | D22 | 6-ch CH5 | flyback diode across coil |
| SV2 | fertigation tank outlet → P1 | solenoid | D23 | 6-ch CH6 | flyback diode across coil |
| SV3 | Zone 1 valve | solenoid | D25 | 6-ch CH2 | flyback diode across coil |
| SV4 | Zone 2 valve | solenoid | D24 | 6-ch CH4 | flyback diode across coil |
| P1 | centrifugal main pump | pump | D26 | 6-ch CH1 | check current vs contact rating |
| P2 | submersible well pump, refills the water tank (assumption) | pump | D27 | 1-ch relay | check current vs contact rating |
| Master | **not used** (decided 2026-12-22); D28 unconnected | – | – | – | firmware still toggles D28, harmless |
| – | CH3 unused | – | – | – | |
| Flow meter | after P1 | input | D2 (interrupt) | – | YF-S201C |

## Inputs
| Sensor | Model | Connected to | Notes |
|---|---|---|---|
| Soil moisture | capacitive (v1.2-style), 3.3 V | esp32-1 GPIO 32/33 = SM1A/SM1B (zone 1), GPIO 34/35 = SM2A/SM2B (zone 2) (ADC1) | raw ADC to the Pi; zone value = mean of the sensors reporting; calibration dry=2900 wet=1300 (placeholder, `data/ble_nodes.json`) |
| Flow meter | YF-S201C | Mega D2 (interrupt) | starts at **450 pulses/L**; calibrate with a bucket test (`Settings.pulses_per_litre`) |
| Tank levels (water + fertigation) | JSN-SR04T-style ultrasonic, 5 V, 1 per tank (model to confirm) | esp32-3: water TRIG 25 / ECHO 34, fert TRIG 26 / ECHO 35; ECHO via 10k/20k divider | distance mm to the Pi; empty=600 full=250 mm (placeholder, `data/ble_nodes.json`); rules: see "Tank rules" above |

## ESP32 node wiring
One sketch for both boards (`firmware/esp32/rayye_node`, fw 0.3.0 in the repo; fw 0.2.0 is what was last flashed, tanks board only); the node number is the build flag and sets the role
(`-DRAYYE_NODE=1` = soil, `-DRAYYE_NODE=3` = tanks). **esp32-2 (the old Zone 2 soil board) is retired**: the sketch refuses
`-DRAYYE_NODE=2` and the Pi ignores its adverts. The spare (ESP-4) is wired like the board it replaces and flashed with that board's node number.

**esp32-1 – SOIL, all 4 sensors** (`-DRAYYE_NODE=1`; advert format 2, 4 channels)
| Sensor | Signal (AOUT) | Zone | Notes |
|---|---|---|---|
| SM1A | GPIO 32 (ADC1_CH4) | 1 | |
| SM1B | GPIO 33 (ADC1_CH5) | 1 | |
| SM2A | GPIO 34 (ADC1_CH6) | 2 | input-only pin |
| SM2B | GPIO 35 (ADC1_CH7) | 2 | input-only pin |

- All four on ADC1 (ADC2 is unusable while the radio is on), 11 dB attenuation, 16 samples averaged; a raw value < 50 or > 4050 is sent as invalid (that sensor only).
- Sensor VCC: the board's **3V3** pin (keeps the output below the ~3.1 V ADC range); all sensor GNDs to the board GND (shared).
- Board power: its own 5 V supply (1 A). GPIO 36 and 39 stay spare (unused).
- Zone value on the Pi = mean of that zone's own sensors that report (zone 1 = SM1A + SM1B, zone 2 = SM2A + SM2B); each sensor has its own calibration in `data/ble_nodes.json`.

**esp32-3 (tanks) – TANKS** (`-DRAYYE_NODE=3`; advert format 1, 2 channels; unchanged)
| Sensor pin | ESP32 | Notes |
|---|---|---|
| Water JSN VCC / GND | 5V (VIN) / GND | |
| Water TRIG | GPIO 25 | 3.3 V trigger; most JSN-SR04T accept it, else add a level shifter |
| Water ECHO | GPIO 34 via divider | ECHO → 10 kΩ → GPIO 34 → 20 kΩ → GND (5 V → 3.33 V); input-only pin |
| Fert JSN VCC / GND | 5V (VIN) / GND | |
| Fert TRIG | GPIO 26 | |
| Fert ECHO | GPIO 35 via divider | same 10 k / 20 k divider; input-only pin |
| Board power | USB 5 V | must also supply the two JSN modules |

Mount each probe at the top of its tank, pointing down. The firmware rejects readings under 40 mm (`TANK_MIN_MM`, was 200; lowered 2026-12-23 after a hand test read 5 cm). Accuracy at close range on real water is **not verified**: a false "far" echo would make a full tank look low, so keep `--no-refill` until it is.

### Firmware build and OTA update (fw 0.3.0) – **compiled only, not tested on hardware**
After each boot the node joins Wi-Fi for 45 s (`OTA_WINDOW_MS` in `config.h`) as `rayye-esp32-<N>` and accepts a firmware upload;
then Wi-Fi goes off and it is BLE-only. No Wi-Fi in that time = same result, BLE-only. A started upload may finish after the window.
Sampling and adverts run in a higher-priority task than OTA; BLE packets are unchanged. Power-cycle the node to open a new window.

1. **Credentials (once):** copy `rayye_node/secrets.example.h` to `rayye_node/secrets.h` and fill in the Wi-Fi name and password (2.4 GHz)
   and an OTA password (8+ characters). `secrets.h` is gitignored; without it the build stops and says so. The `.bin` contains these values: do not share it.
2. **Compile** (one line; tanks: `-DRAYYE_NODE=3` and `build/node3`). `PartitionScheme=min_spiffs` is required: two app slots of 1,966,080 B.
   With Wi-Fi the sketch no longer fits the default scheme (1,310,720 B).
   ```powershell
   arduino-cli compile --fqbn esp32:esp32:esp32:PartitionScheme=min_spiffs --build-property "compiler.cpp.extra_flags=-DRAYYE_NODE=1" --output-dir firmware/esp32/rayye_node/build/node1 firmware/esp32/rayye_node
   ```
3. **First flash by USB, each board, same partition scheme** (OTA cannot change the partition table, and 0.2.0 has no OTA). Set the board's COM port:
   ```powershell
   arduino-cli upload -p COM4 --fqbn esp32:esp32:esp32:PartitionScheme=min_spiffs --input-dir firmware/esp32/rayye_node/build/node1 firmware/esp32/rayye_node
   ```
   Serial (115200) should show `ota: window open, ...` and, after 45 s, `ota: window closed ... longest advert gap N ms` (target under 15,000).
4. **Later updates by OTA:** compile, start the helper on a PC on the same network, then power-cycle the node:
   ```powershell
   python firmware/esp32/tools/ota_upload.py rayye-esp32-1
   ```
   It takes the OTA password from `secrets.h`, refuses an image built for another node, and waits up to 120 s. If the name is not found, use the IP from
   the serial log: `ota_upload.py <IP> --node 1`. The node connects back to TCP port 45454 on the PC, so Windows Firewall must allow Python.

- Changing the OTA password: the running firmware still expects the old one. Upload with the old value (`--secrets <file with the old password>`) or by USB.
- An image that crashes at boot is not rolled back automatically; recover by USB. Keep the USB port reachable.
- A tank reading during an upload can be wrong or missing (flash writes disturb the echo timing), and the node reboots at the end: update when no zone is running.

## Power
- Pi supply: TBD (brown-out reboot seen 2026-11-29 – use an official 5.1 V 3 A supply).
- **2026-12-22: Pi undervoltage seen** (`dmesg` "Undervoltage detected!", `get_throttled=0x50000`) while the Mega, powered from the Pi's USB and feeding the relay board, switched relays; the Mega's USB link dropped and re-enumerated several times (`Errno 5`). Not fixed: needs a good 5 V / 3 A Pi supply, the Mega on its own 7-12 V adapter, and the relay coils on a separate 5 V supply (GND tied to the Mega GND).
