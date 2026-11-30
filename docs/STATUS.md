# Rayye – Status

_Last updated: 2026-11-30_

## Where things stand
- **Hardware:** all components in hand; hands-on build almost finished.
- **Backend:** repo is at v0.4.0-alpha.3 – cloud `tick()` is now monitoring-only (alerts + session
  timeouts, never starts watering). 22/22 tests pass. Not yet built/deployed: the VM alpha container
  (`rayye-alpha`, 127.0.0.1:8001) still runs v0.4.0-alpha.2.
  Production (`rayye-api`) still runs 0.3.2 – checksum matches the repo.
- **Edge (Pi `rayyeport`):** heartbeat works end to end Pi → SSH tunnel → alpha:
  health check + `POST /devices/{id}/heartbeat`, `last_seen` recorded.
  One-shot HTTP retry added for the uvicorn keep-alive race. `edge/main.py` is still empty.
- **Firmware:** Mega v0.1 written (`firmware/mega/rayye_mega/`): SET/ALLOFF/STATUS/PING with ACK/NAK,
  boot-safe OFF, 3 s comms watchdog + master cut, AVR hardware watchdog, flow pulse count.
  Not yet compiled or bench-tested. ESP32 not started.
- **App:** Flutter 1.2.0, fully simulated (Random + 4 s timer). Firebase auth works.
  Supabase initialised but unused.
- **Repo:** restructured into `app/ backend/ edge/ firmware/ docs/` (2026-11-30).

## Next 3 tasks
1. ~~Copy the edge code from the Pi into `edge/`~~ done 2026-11-30 (offline tests pass).
2. Build + deploy backend 0.4.0-alpha.3 to the alpha container (replace alpha.2).
3. Write `edge/main.py` as the decision-maker service (systemd).

## Waiting on Mostafa
- Active-LOW/HIGH result for the 6-ch and 1-ch relay boards (sets `RELAY_ACTIVE_LOW` / `MASTER_ACTIVE_LOW`).
- Valve and pump voltages/currents (relay contact rating, supply sizing).
- Mega pin for SV1–SV4, pump 1–2, MV1, flow meter.
- MV1: paired in the Tuya app. `edge/mv1_tuya.py` is a SIMULATED placeholder (final interface);
  real tinytuya driver needs the local key from the wizard (devices.json, Pi only).
- Soil sensor model and number of ESP32 nodes.

## Known issues / cautions
- Pi had a brown-out reboot on 2026-11-29 – check the power supply.
- Pi shell history may still contain the alpha token – clear it.
- `rayyeport` is not yet registered on production; do that before the new heartbeat targets it.
- Pi `.env` points at production; alpha runs use command-line overrides only.
