# Rayye – Hardware

_Fill in the TBDs; firmware and `edge/main.py` depend on them._

## Controllers
| Device | Details |
|---|---|
| Raspberry Pi 4 | hostname `rayyeport`, user `mostaff523`, code in `~/rayye` |
| Arduino Mega | relay driver, USB serial to the Pi |
| ESP32 nodes | 3 + 1 spare: esp32-1 (Zone 1 soil), esp32-2 (Zone 2 soil), esp32-3 (water + fert tank level); BLE advert, the Pi only listens. Sketch `firmware/esp32/rayye_node`, built with esp32 Arduino core 4.0.0 (>= 4.0 required). Wiring: see "ESP32 node wiring" below |

## Relay boards
| Board | Use | Logic | Notes |
|---|---|---|---|
| 6-ch 5 V, optocoupled | SV1–SV4, P1, P2 | **active-LOW (confirmed 2026-12-01)** | remove JD-VCC jumper, coils on separate 5 V supply |
| 1-ch 5 V | Master actuator-supply cut (proposed) | TBD (verify) | drops all actuator power if the Mega watchdog trips |

## Hydraulic layout (confirmed by Mostafa 2026-11-30)
```
 water tank ──SV1──┐
                   ├──► P1 (centrifugal main pump) ──► MV1 ──► flow meter ──┬──SV3──► Zone 1
 fert. tank ──SV2──┘                                                        └──SV4──► Zone 2

 simulated well ──► P2 (submersible) ──► water tank        (P2 role: assumption – confirm)
```
Fertigation: the trigger is TBD; the source (SV1 or SV2) is chosen manually or by a schedule
for now (`python -m edge.main --source water|fert|schedule`).

## Hard interlocks (enforced by the Pi, `edge/edge/interlocks.py`)
| # | Rule |
|---|---|
| 1 | SV1 (water tank) and SV2 (fertigation tank) are **never open together** |
| 2 | P1 runs only with **exactly one** source valve open (SV1 or SV2) |
| 3 | P1 runs only with **MV1 open** |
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
The Mega does **not** enforce these (it only switches outputs; see DECISIONS.md).

Start order: SV1/SV2 + SV3/SV4 ON and MV1 open → P1 ON, **at least 3 s after the last valve ON command and only once MV1
is confirmed open** (whichever is later; `Settings.p1_lead_s`, decided 2026-12-18). This holds for every P1 start (automatic
run, `water_zone`, restore after a Mega reboot / watchdog trip). A stop during those 3 s means P1 never starts. P2 has no
valves and starts at once. Stop: P1 + P2 OFF → 1 s → valves OFF →
MV1 closed – the same order the Mega uses for its own safe shutdown (PROTO=2: ALLOFF, link
watchdog, max-ON). Power loss / E-stop / hardware-watchdog reset still drop everything at once.

## Output map (pins proposed 2026-11-30 – confirm when wired)
| Output | Role | Type | Mega pin | Relay | Notes |
|---|---|---|---|---|---|
| SV1 | water tank outlet → P1 | solenoid | D22 | 6-ch IN1 | flyback diode across coil |
| SV2 | fertigation tank outlet → P1 | solenoid | D23 | 6-ch IN2 | flyback diode across coil |
| SV3 | Zone 1 valve | solenoid | D24 | 6-ch IN3 | flyback diode across coil |
| SV4 | Zone 2 valve | solenoid | D25 | 6-ch IN4 | flyback diode across coil |
| P1 | centrifugal main pump | pump | D26 | 6-ch IN5 | check current vs contact rating |
| P2 | submersible well pump, refills the water tank (assumption) | pump | D27 | 6-ch IN6 | check current vs contact rating |
| Master | supply cut | – | D28 | 1-ch | in series with an E-stop button |
| MV1 | main line after P1 | Tuya smart motorised valve | – | – | Pi controls it locally over Wi-Fi (tinytuya) |
| Flow meter | after MV1 | input | D2 (interrupt) | – | YF-S201C |

## Inputs
| Sensor | Model | Connected to | Notes |
|---|---|---|---|
| Soil moisture | capacitive (v1.2-style), 3.3 V | esp32-1 GPIO36/33 = SM1A/SM1B, esp32-2 GPIO36/33 = SM2A/SM2B (ADC1) | raw ADC to the Pi; zone value = mean of the sensors reporting; calibration dry=2900 wet=1300 (placeholder, `data/ble_nodes.json`) |
| Flow meter | YF-S201C | Mega D2 (interrupt) | starts at **450 pulses/L**; calibrate with a bucket test (`Settings.pulses_per_litre`) |
| Tank levels (water + fertigation) | JSN-SR04T-style ultrasonic, 5 V, 1 per tank (model to confirm) | esp32-3: water TRIG 25 / ECHO 34, fert TRIG 26 / ECHO 35; ECHO via 10k/20k divider | distance mm to the Pi; empty=600 full=250 mm (placeholder, `data/ble_nodes.json`); rules: see "Tank rules" above |

## ESP32 node wiring
One sketch for all boards (`firmware/esp32/rayye_node`); role and node number are build flags.
The spare (ESP-4) is wired like the board it replaces and flashed with that board's role + node number.

**esp32-1 (Zone 1) and esp32-2 (Zone 2) – SOIL** (`-DRAYYE_ROLE=ROLE_SOIL -DRAYYE_NODE=1|2`)
| Sensor pin | ESP32 | Notes |
|---|---|---|
| SM1A / SM2A VCC | 3V3 | 3.3 V supply keeps the output below the ~3.1 V ADC range |
| SM1A / SM2A AOUT | GPIO 36 (VP, ADC1_CH0) | input-only; ADC1 only – ADC2 is unusable while the radio is on |
| SM1B / SM2B VCC | 3V3 | |
| SM1B / SM2B AOUT | GPIO 33 (ADC1_CH5) | |
| both GND | GND | |
| Board power | USB 5 V | |

**esp32-3 (tanks) – TANKS** (`-DRAYYE_ROLE=ROLE_TANKS -DRAYYE_NODE=3`)
| Sensor pin | ESP32 | Notes |
|---|---|---|
| Water JSN VCC / GND | 5V (VIN) / GND | |
| Water TRIG | GPIO 25 | 3.3 V trigger; most JSN-SR04T accept it, else add a level shifter |
| Water ECHO | GPIO 34 via divider | ECHO → 10 kΩ → GPIO 34 → 20 kΩ → GND (5 V → 3.33 V); input-only pin |
| Fert JSN VCC / GND | 5V (VIN) / GND | |
| Fert TRIG | GPIO 26 | |
| Fert ECHO | GPIO 35 via divider | same 10 k / 20 k divider; input-only pin |
| Board power | USB 5 V | must also supply the two JSN modules |

Mount each probe at the top of its tank, pointing down, at least 200 mm (blind zone) above the full level.

## Power
- Pi supply: TBD (brown-out reboot seen 2026-11-29 – use an official 5.1 V 3 A supply).
