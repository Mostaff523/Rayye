# Rayye – Architecture

```
 ESP32 soil nodes ──BLE──►  Raspberry Pi 4 (rayyeport)  ──USB serial──►  Arduino Mega ──► relays
                            * decides when to water                      * executes commands
                            * local SQLite log                           * ACKs every command
                            * polls cloud for commands                   * watchdog: Pi silent → all OFF
                                    │
                                    │ HTTPS (alpha: SSH tunnel to 127.0.0.1:8001)
                                    ▼
                     FastAPI + SQLite on Azure VM (Docker, Caddy)
                     * config, history, alerts, command relay
                     * https://rayye-api.italynorth.cloudapp.azure.com
                                    ▲
                                    │ HTTPS + Firebase ID token
                              Flutter app
```

## Physical system
- 2 × 1 m plant bed over a water reservoir; Field A and Field B.
- Outputs: SV1–SV4 solenoid valves, MV1 (Tuya smart motorised valve), 2 pumps.
- Inputs: soil moisture (ESP32 nodes), flow meter, reservoir level.

## Responsibilities
| Part | Owns | Must not |
|---|---|---|
| Mega | Switching outputs, watchdog, boot-safe OFF | Decide anything |
| Pi | Watering decisions, safety rules, sensor fusion, local log | Depend on the cloud to water |
| Cloud | Config, history, alerts, relaying user commands | Switch outputs directly |
| App | Display, manual commands, settings | Talk to the Pi directly |

## Device registry (backend)
| kind | allowed transport |
|---|---|
| raspberry-pi | wifi (its link to the cloud) |
| esp32 | ble or wifi (its link to the Pi) |
| arduino-mega | usb-serial |

## Protocols
- **Pi ↔ Mega serial:** PROTO=2 (2026-12-01) – see **[SERIAL_PROTOCOL.md](SERIAL_PROTOCOL.md)**.
  Line-based `<CMD> <id> [args]` → `ACK <id> …` / `NAK <id> <reason>`, plus `EVT` lines;
  the Pi sends something every 1 s or the Mega switches everything OFF after 3 s.
  Every Mega shutdown (ALLOFF, watchdog, max-ON) stops the pumps first and closes the valves 1 s later.
- **Pi ↔ Cloud:** heartbeat, telemetry batches, `GET` command queue, `POST` command ACK.
