# Rayye – Hardware

_Fill in the TBDs; firmware and `edge/main.py` depend on them._

## Controllers
| Device | Details |
|---|---|
| Raspberry Pi 4 | hostname `rayyeport`, user `mostaff523`, code in `~/rayye` |
| Arduino Mega | relay driver, USB serial to the Pi |
| ESP32 nodes | count: TBD, BLE to the Pi |

## Relay boards
| Board | Use | Logic | Notes |
|---|---|---|---|
| 6-ch 5 V, optocoupled | SV1–SV4, Pump 1, Pump 2 | active-LOW (verify) | remove JD-VCC jumper, coils on separate 5 V supply |
| 1-ch 5 V | Master actuator-supply cut (proposed) | TBD (verify) | drops all actuator power if the Mega watchdog trips |

## Output map (proposed 2026-11-30 – confirm when wired)
| Output | Type | Mega pin | Relay | Notes |
|---|---|---|---|---|
| SV1 | solenoid | D22 | 6-ch IN1 | flyback diode across coil |
| SV2 | solenoid | D23 | 6-ch IN2 | flyback diode across coil |
| SV3 | solenoid | D24 | 6-ch IN3 | flyback diode across coil |
| SV4 | solenoid | D25 | 6-ch IN4 | flyback diode across coil |
| Pump 1 | pump | D26 | 6-ch IN5 | check current vs contact rating |
| Pump 2 | pump | D27 | 6-ch IN6 | check current vs contact rating |
| Master | supply cut | D28 | 1-ch | in series with an E-stop button |
| MV1 | Tuya smart motorised valve | – | – | Pi controls it locally over Wi-Fi (tinytuya) |
| Flow meter | input | D2 (interrupt) | – | |

## Inputs
| Sensor | Model | Connected to | Notes |
|---|---|---|---|
| Soil moisture | TBD | ESP32 | calibration: dry=TBD wet=TBD |
| Flow meter | TBD | Mega pin TBD | pulses per litre: TBD |
| Reservoir level | TBD | TBD | |

## Power
- Pi supply: TBD (brown-out reboot seen 2026-11-29 – use an official 5.1 V 3 A supply).
