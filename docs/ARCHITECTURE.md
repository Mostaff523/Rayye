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

## Cloud API v0.4 (contract, 2026-12-01)

Backend `0.4.0-alpha.6` (alpha.5: `refill_tank`; alpha.6: alerts screen routes, thresholds, per-device tokens). All times are UTC epoch seconds (float). Bodies are JSON; unknown fields → 422.
The cloud **never switches anything**: it stores what the Pi reports and relays what the user asks.
The Pi decides whether to carry out a command (interlocks, lockout, tank level) and says so in its ACK.

### Auth
| Caller | Header | Accepted on |
|---|---|---|
| Pi (device), per-device token | `Authorization: Bearer rdt_…` (one token per `device_id`, alpha.6) | device routes only; on routes with `{device_id}` in the path only its **own** id (403 otherwise) |
| Pi / ops, shared token | `Authorization: Bearer <RAYYE_API_TOKEN>` (kept so alpha and the laptop edge keep working) | device routes **and** app routes (admin/ops) |
| Flutter app | `Authorization: Bearer <Firebase ID token>` (`FirebaseAuth.instance.currentUser.getIdToken()`) | app routes only |

Firebase ID token check (no Admin SDK; Google's public certs, cached per `Cache-Control`):
RS256, `kid` in Google's cert set, `aud` = `RAYYE_FIREBASE_PROJECT_ID` (`rayye-4de2f`),
`iss` = `https://securetoken.google.com/<project>`, `exp`/`iat`/`auth_time` valid (30 s leeway), `sub` non-empty,
**and** `sub` (the Firebase UID) listed in `RAYYE_FIREBASE_ALLOWED_UIDS` (comma-separated).
Empty allowlist → every Firebase user is refused (fail closed: anyone can sign up in the app, and
these routes move water). Errors: 401 missing/invalid/expired token, 403 valid token but UID not allowed,
503 Google certs unreachable and none cached. The `WS /ws/live` first message `{"token": …}` accepts either kind.

Device routes: `POST /devices/{id}/heartbeat`, `POST /telemetry`, `POST /water-levels`,
`GET /devices/{id}/commands`, `POST /devices/{id}/commands/{cid}/ack`, `POST /devices/{id}/telemetry/batch`,
`GET /devices/{id}/config`. `POST /devices` (registration) takes the **shared** token only.
Everything else is an app route; a per-device token there → 401 (a stolen Pi token cannot queue commands).
The legacy `POST /telemetry` / `POST /water-levels` have no `{device_id}` in the path, so any valid device token is accepted.

**Per-device tokens (alpha.6).** Format `rdt_` + 43 url-safe chars (256 bits). The DB table `device_tokens` keeps
only `sha256:<hex>` plus `created_at`, `last_used_at` (written at most once a minute), `revoked_at`; one active token per
device. Issued with `backend/tools/issue_device_token.py issue --device <id> --out <new file>` against the SQLite file
(inside the container on the VM): the token goes only into that file (created new, mode 0600, never overwritten), never
to the terminal or a log. `--rotate` replaces an active token (the old one stops at once), `revoke` disables it, `list`
shows who has one (no secrets). The device must already be registered. Edge side: same header, only the token file changes.

### Actuator registry
Fixed set, seeded on start; mirrors HARDWARE.md. The state is **what the Pi last reported**, never a wish.
| id | kind | controller | role | zone_id |
|---|---|---|---|---|
| SV1 | solenoid | mega | water tank outlet → P1 | – |
| SV2 | solenoid | mega | fertigation tank outlet → P1 | – |
| SV3 | solenoid | mega | Zone 1 valve | 1 |
| SV4 | solenoid | mega | Zone 2 valve | 2 |
| P1 | pump | mega | main pump | – |
| P2 | pump | mega | well pump, refills water tank (assumption) | – |
| MV1 | motorised-valve | tuya | main line after P1 | – |

- `GET /actuators` → `[{"id":"SV1","kind":"solenoid","controller":"mega","role":"…","zone_id":null,"enabled":true,"state":"on"|"off"|null,"state_at":<t>|null,"state_received_at":<t>|null}]`
- `GET /actuators/{id}` → one record, 404 if unknown.
- `PUT /actuators/{id}` `{"enabled": false}` → disables manual `set_actuator` commands for it (e.g. not wired yet).

### Alerts (notifications) – app routes (alpha.6 adds filters, count, clear all)
Alerts are the `notifications` rows the cloud creates (low water level, device timeout, edge lockout
`actuator_failure`, excessive moisture, …). "Clearing" = marking read; nothing is deleted (reports/CSV keep the history).
- `GET /notifications?unread=false&limit=200&before_id=` → newest first. Defaults = the old behaviour (newest 200, read and
  unread). `unread=true` → only uncleared; `before_id` → the page older than that id; `limit` 1–500 (422 otherwise).
  Row: `{"id","event_type","severity","zone_id","message","created_at","read_at"|null,"push_status"}`.
- `GET /notifications/unread-count` → `{"unread": 4, "by_type": {"low_water_level": 3, …}, "by_severity": {"high": 3, "critical": 1}}`
  (badge on the dashboard / alerts tab).
- `POST /notifications/{id}/read` → `{"read": id}`; 404 if unknown. Repeating it keeps the first `read_at`.
- `POST /notifications/read-all` body `{"up_to_id": <newest id the screen showed>}` (or no body = everything) →
  `{"read": <rows changed>, "up_to_id": …}`. With `up_to_id`, an alert that arrived after the list was loaded stays unread.

### Watering thresholds – config the app edits and the Pi reads (alpha.6)
Per zone: `low` = the Pi starts watering below this moisture % (edge `dry_pct`), `high` = wet enough (stop target and
`excessive_moisture` alert above it). Stored in `zones.low/high`. **Changing them switches nothing**: no command is queued,
a running run is not stopped; the Pi picks them up on its next config read and decides itself (its own bounds still apply).
- `GET /zones/{id}/thresholds` → `{"zone_id":1,"name":"Zone 1","low":30,"high":55,"plant_id":null,"growth_stage":"vegetative",
  "effective":{"low":30,"high":55}|null,"source":"zone"|"plant_stage","updated_at":<t>|null,"updated_by":"firebase:<uid>"|null}`.
  `effective` = what the Pi gets; `null` when the zone follows a plant whose stage has no band yet.
- `PUT /zones/{id}/thresholds` `{"low":25,"high":60}` → 200 with the same shape. 0–100, `high − low ≥ 5` (no start/stop on
  sensor noise), unknown fields → 422; unknown zone → 404; zone with a `plant_id` → 409 (edit `PUT /plants/{pid}/stages`).
  Only `low`/`high` change (unlike `PUT /zones/{id}`, which replaces every field and stops a simulated session). An event
  `config` "thresholds 30/55 -> 25/60 by firebase:<uid>" is logged.
- Pi: `GET /devices/{device_id}/config` (device token) → `{"device_id":"rayyeport","version":"<16 hex>","zones":[{"zone_id":1,
  "name":"Zone 1","mode":"manual","low":30,"high":55,"updated_at":<t>|null}],"server_time":<t>}`. `version` is a hash of the
  zone list: same version = nothing changed. `low`/`high` `null` = keep the Pi's own default. Updates `last_seen`.
  Edge use (not built yet): read it e.g. every 60 s and at start, keep the last good copy in SQLite, run on it offline.

### Command queue (app → cloud → Pi, polled)
Lifecycle: `queued` → `delivered` (Pi has fetched it at least once) → `done` | `rejected` | `failed` (the Pi's ACK).
Also `expired` (not ACKed before `expires_at`) and `cancelled` (app cancelled before delivery).

Command types and `args`:
| type | args | Pi does |
|---|---|---|
| `water_zone` | `zone_id` (int, existing), `duration_s` 1–600, `source` `"water"`\|`"fert"` (default `"water"`) | a normal start/stop run, all interlocks apply |
| `stop_all` | – | stop everything in the safe order |
| `set_actuator` | `actuator` (registry id, enabled), `on` (bool), `duration_s` 1–600 (required when `on`) | manual output test; the Pi refuses anything its interlocks forbid (e.g. P1 alone) |
| `reset_lockout` | – | clear a stored edge lockout |

App routes:
- `POST /commands` `{"device_id":"rayyeport","type":"water_zone","args":{"zone_id":1,"duration_s":120},"ttl_s":120}` → **201**
  `{"id":17,"device_id":…,"type":…,"args":{…},"status":"queued","requested_by":"firebase:<uid>"|"device-token","created_at":…,"expires_at":…,"delivered_at":null,"delivery_count":0,"acked_at":null,"result_detail":null}`.
  `ttl_s` 10–600, default 120: a "water Zone 1" must not run an hour later when the Pi comes back online.
  `device_id` must be a registered `raspberry-pi` (404 otherwise). Bad type/args → 422.
- `GET /commands?device_id=&status=&limit=50` → newest first (limit 1–200).
- `GET /commands/{id}` → one command (the app polls this to show the ACK).
- `POST /commands/{id}/cancel` → `cancelled` if still `queued`; 409 if already delivered or finished.

Pi routes:
- `GET /devices/{device_id}/commands` → `{"commands":[…], "server_time": <t>}`: every `queued` or `delivered`
  command for this device whose `expires_at` is in the future, oldest first (max 20). Marks each `delivered`
  (first `delivered_at`, `delivery_count`+1). A GET is safe to repeat: **un-ACKed commands come back on every poll**
  until ACKed or expired. The Pi must therefore remember the command IDs it has already executed (local SQLite)
  and, when one comes back, only re-send the ACK – never execute it twice.
- `POST /devices/{device_id}/commands/{cid}/ack` `{"result":"done"|"rejected"|"failed","detail":"…"}` → 200 with the
  command. Idempotent: the same `result` again → 200 with `"duplicate": true`, nothing changes; a different
  `result` after an ACK → 409. A late ACK for an `expired` command is still recorded (the Pi's truth wins);
  for a `cancelled` one → 409. Command of another device / unknown → 404.

Polling cadence (edge): every 5 s while online. Commands are fetched off the control thread.

### Telemetry batch upload (Pi → cloud, idempotent)
`POST /devices/{device_id}/telemetry/batch`
```json
{"records": [
  {"id": "6f1c…-000123", "kind": "soil_moisture", "at": 1764590000.0, "zone_id": 1, "node_id": "esp32-1", "sensor_id": "SM1A", "value": 41.5},
  {"id": "…-000124", "kind": "tank_level", "at": …, "sensor_id": "tank-water", "value": 63.0},
  {"id": "…-000125", "kind": "flow", "at": …, "lpm": 2.1, "litres_total": 14.3},
  {"id": "…-000126", "kind": "actuator_state", "at": …, "actuator": "P1", "on": true},
  {"id": "…-000127", "kind": "event", "at": …, "severity": "critical", "message": "lockout: no flow", "alert": "actuator_failure"}
]}
```
- 1–500 records. `id` (1–64 chars) is generated by the Pi and **unique per device forever** (recommended:
  `<edge-db uuid>-<local row id>`, so a rebuilt edge DB never reuses an id). `at` = when it was measured (Pi clock).
- Dedupe key = `(device_id, id)`. A record already stored is skipped, so re-sending a whole batch, or an
  overlapping one, never creates duplicates, and side effects (alerts, readings, actuator state) happen once.
- Response 200 `{"accepted": 3, "duplicates": 2, "rejected": [{"id":"…","error":"unknown zone 9"}], "received_at": <t>}`.
  `rejected` = records that are well-formed but unusable (unknown zone/actuator, `at` before 2025-01-01 or
  more than 5 min in the future – a Pi with no NTP yet). They are not stored; the Pi should mark them done
  and log them, not resend forever. A malformed batch (wrong types, unknown kind) → 422 and nothing is stored.
- The Pi marks its rows synced only after a 200; on any error it re-sends them next cycle. This is an
  application-level resend of an idempotent request, not an HTTP auto-retry (DECISIONS 2026-11-29 still holds).
- Side effects: `soil_moisture` → `readings` (feeds `/status`, history, reports; `received_at` = `at`);
  `tank_level` → `water_levels` + `low_water_level` alert below `low_water_level_pct` (max once an hour);
  `actuator_state` → registry state (only if newer than the stored one); `event` with `alert` (one of the
  notification types) → notification; `flow` stored only. Device `last_seen` is updated.
- Every record is kept raw in `telemetry_records` for history/export.

### Edge behaviour (`edge/edge/cloud.py`, `edge/edge/main.py`)
- **Threads:** command poller (5 s) and telemetry uploader (10 s, repeats at once while a backlog > 500 remains)
  run beside the heartbeat with `--cloud`. They never touch hardware; commands go to the control thread
  (`Controller.submit_command`, 15 s wait, a timed-out command is dropped and ACKed `failed`).
- **Exactly once:** the command id is stored in the edge SQLite before it runs. Un-ACKed repeat -> only the stored result is
  re-ACKed. Started-without-result after a Pi restart -> ACK `failed`, never re-run. ACK 404/409 -> stop re-sending.
- **ACK meaning:** `done` for `water_zone` = the run **started** (not finished); `rejected` = the Pi refused (lockout, tank empty,
  rain, link down, busy, interlock, unknown zone); `failed` = edge error / restart / control loop busy.
- **Cloud cap = Pi cap:** the cloud rejects `duration_s` > 600 (422), same as the Pi's `max_run_s` (600 s -> `rejected`).
  `set_actuator` works for SV1-SV4 and P2 only; **P1 and MV1 are refused** (they only run inside a zone run); the Pi checks
  the hard interlocks against the real output state. A commanded run ignores wet soil; every safety stop still applies.
  `stop_all` stops the run and manual outputs in the safe shutdown order.
- **Records sent:** `soil_moisture` (zone, node `esp32-<zone>`, sensor) / `tank_level` (`tank-water`, `tank-fert`) / `flow`
  (`litres_total` since edge start) every 30 s; `actuator_state` on change (SV1-4, P1, P2, MV1); `event` for every logged event,
  lockouts with `alert: actuator_failure`. Ids `<edge uuid>-<outbox row id>`. 200 -> rows synced, `rejected` ids settled + logged;
  422 -> batch halved until the bad record is isolated and dropped.
