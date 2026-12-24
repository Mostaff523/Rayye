# Rayye 0.3 implementation matrix

## Working and tested in software simulation

- Two seed zones and three seed devices; expandable plant/soil catalog; growth stages with distinct thresholds.
- Zone limits: max seconds, cooldown, estimated liters per day, flow-rate estimate, simultaneous-zone capacity, stop on upper threshold or timeout.
- Manual timed start/stop, preservation of auto mode on completion, global emergency stop.
- Device heartbeats, 4 planned soil sensor assignments, low-level sensor ingestion (3 planned); stale-data handling.
- In-app notifications, history and unread statuses; dashboard, summary windows, Saturday-based weeks, UTC epoch time, local display dates.
- Daily, weekly, monthly on-demand CSV; monthly archive CLI; migrations from simple v0.2 zone database; automated integration tests.
- REST/OpenAPI documentation and 10-second WebSocket snapshots.

## Not represented as complete

- Arduino Mega USB Serial device driver and protocol implementation: design only. Included firmware sketch demonstrates heartbeat and output-off safe state and intentionally does not actuate hardware.
- ESP32 communication protocol/firmware integration: pending actual network and message schema.
- FCM mobile push: notifications are queued in SQLite but not delivered to devices. Push requires Firebase credentials and token lifecycle.
- Pump/valve fault confirmation: requires current sensor, valve status or flow feedback. An event category exists but no false 'failure detected' claims are made.
- Secure public internet access: deployment design guidance, no hosted server or configured VPN.
- Automatic monthly archiving: CLI available; cron/Task Scheduler not installed.
- Auto water use while no tank sensor readings: system operates under software-only assumptions; do not use on hardware without validated tank-sensor interlocks.
- Real pump simultaneous operating capacity remains unverified; software defaults to two active zones purely for simulation.
- Weather-based watering suggestions, trained ML prediction, and watering schedules are postponed as requested (a read-only weather forecast exists since v0.4.0-alpha.8).

## Important limitations and risks

This is an educational prototype. It is not an electrical safety controller. The emergency stop shuts down simulated software sessions only. True fail-off during an OS crash must be independent of the Pi and verified physically. Sensor calibrations, valve counts, electrical polarity, maximum fill rates, and relay wiring are not known. Back up the SQLite database independently from monthly CSV reports.

## v0.3.1 Azure preparation (implemented)

- Dockerfile/.dockerignore for a single-process FastAPI container; configurable DB file path and deployment label.
- Exact-origin optional browser CORS configuration and `/ready` database health endpoint.
- `.env.example` and `docs/AZURE_DEPLOYMENT.md` with secure service configuration guidance.
- Not implemented: cloud database migration, Azure provisioning, device/cloud sync, Azure identities and production authentication, actual actuator controls, production hosted deployment.

## v0.4.0 edge registration (alpha.2)

- Version is defined once in `app/main.py` (`API_VERSION`) and used by both `/health` and the OpenAPI schema.
- Device kinds: `arduino-mega`, `esp32`, `raspberry-pi`. Transports are validated per kind: Mega uses `usb-serial`, ESP32 uses `wifi` or `ble` (its link to the Pi), and the Pi uses `wifi` (its link to this service). Other pairs return 422.
- Tests: `tests/test_v040_devices.py` covers Pi registration, heartbeat advancing `last_seen`, BLE ESP32 registration, invalid pairs, and auth.
- Behaviour to expect when testing:
  - A device that has sent at least one heartbeat and then goes quiet for more than 16 minutes raises a `device_disconnected` notification, repeated at most once an hour.
  - `/telemetry` updates `last_seen` by the payload `node_id`, so an ESP32's registered `id` must equal the `node_id` it sends.
- alpha.1 (built on the VM as `rayye-api:0.4.0-alpha.1`) accepted any kind/transport combination and had no v0.4.0 tests. alpha.2 supersedes it.
- Not implemented: Pi edge client sync against this service, real BLE telemetry path, updated Azure deployment notes.

## v0.4.0-alpha.3 monitoring-only cloud

- `tick()` no longer starts or stops watering based on moisture. The Pi edge controller is the decision-maker (`docs/DECISIONS.md`, 2026-11-29).
- `tick()` still: ends simulated sessions at their maximum duration / daily allowance, raises `device_disconnected` alerts, and raises `sensor_disconnected` alerts (max once an hour) for `auto` zones with missing/stale readings or unconfigured growth thresholds.
- `mode='auto'` now means "the Pi waters this zone automatically". Manual start/stop and `/stop` behave as before.
- The "Manual timed start/stop, preservation of auto mode" and "stop on upper threshold" items in the 0.3 matrix above now describe the Pi's job, not this service's.
- Tests: `test_auto_mode_is_monitoring_only`, `test_manual_session_not_cut_by_moisture`, `test_stale_sensor_in_auto_zone_alerts_once`; growth-stage test kept for thresholds only. 22/22 pass.

## v0.4.0-alpha.4 control plane

- Contract: `docs/ARCHITECTURE.md` (repo root), "Cloud API v0.4". Code: `app/control.py`, `app/firebase_auth.py`.
- Actuator registry (SV1–SV4, P1, P2; MV1 until it was removed from the design on 2026-12-24), command queue with IDs/TTL/ACK, idempotent telemetry batches,
  Firebase ID-token auth (UID allowlist) on app routes; device routes accept only `RAYYE_API_TOKEN`.
- New dependency: `PyJWT[crypto]`. New env: `RAYYE_FIREBASE_PROJECT_ID`, `RAYYE_FIREBASE_ALLOWED_UIDS`.
- Tests: `tests/test_v040_control.py`. 70/70 pass.
