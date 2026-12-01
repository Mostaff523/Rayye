# Rayye – Hardware

_Fill in the TBDs; firmware and `edge/main.py` depend on them._

## Controllers
| Device | Details |
|---|---|
| Raspberry Pi 4 | hostname `rayyeport`, user `mostaff523`, code in `~/rayye` |
| Arduino Mega | relay driver, USB serial to the Pi |
| ESP32 nodes | 2 (one per zone, 2 soil sensors each), BLE to the Pi |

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
| – | Further interlocks: TBD (e.g. P2 vs tank level, P1 vs tank empty – see the tank-empty hook) |

The Pi checks every `SET x 1` against these before sending it, and checks the state the Mega
reports every tick. A breach (stuck relay, wiring fault) → P1 OFF + lockout. A relay the Pi
did not command is only seen through STATUS, so detection takes up to ~1.2 s while pumping.
The Mega does **not** enforce these (it only switches outputs; see DECISIONS.md).

Start order: SV1/SV2 + SV3/SV4 ON and MV1 open → P1 ON. Stop: P1 + P2 OFF → 1 s → valves OFF →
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
| Soil moisture | TBD | ESP32 – one node per zone, **2 sensors per zone** (SM1A/SM1B → Zone 1, SM2A/SM2B → Zone 2) | zone value = mean of the sensors reporting; calibration: dry=TBD wet=TBD |
| Flow meter | YF-S201C | Mega D2 (interrupt) | starts at **450 pulses/L**; calibrate with a bucket test (`Settings.pulses_per_litre`) |
| Tank levels (water + fertigation) | ultrasonic, model TBD | TBD | activation logic TBD – edge `tank_empty()` hook, placeholder: < 15 % = empty |

## Power
- Pi supply: TBD (brown-out reboot seen 2026-11-29 – use an official 5.1 V 3 A supply).
