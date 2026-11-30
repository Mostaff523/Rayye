# Rayye – Status

_Last updated: 2026-11-30_

## Where things stand
- **Hardware:** all components in hand; hands-on build almost finished.
- **Backend:** v0.4.0-alpha.2 runs as an isolated alpha container on the Azure VM
  (`rayye-alpha`, 127.0.0.1:8001, restart `unless-stopped`). 20/20 tests pass.
  Production (`rayye-api`) still runs 0.3.2 – checksum matches the repo.
- **Edge (Pi `rayyeport`):** heartbeat works end to end Pi → SSH tunnel → alpha:
  health check + `POST /devices/{id}/heartbeat`, `last_seen` recorded.
  One-shot HTTP retry added for the uvicorn keep-alive race. `edge/main.py` is still empty.
- **Firmware:** Mega watchdog reference sketch only (`firmware/mega/`). ESP32 not started.
- **App:** Flutter 1.2.0, fully simulated (Random + 4 s timer). Firebase auth works.
  Supabase initialised but unused.
- **Repo:** restructured into `app/ backend/ edge/ firmware/ docs/` (2026-11-30).

## Next 3 tasks
1. Copy the edge code from the Pi into `edge/` and commit.
2. Backend: make the cloud auto-watering (`tick()`) monitoring-only.
3. Write `edge/main.py` as the decision-maker service (systemd).

## Waiting on Mostafa
- Relay board model, channel count, active-LOW/HIGH.
- Mega pin for SV1–SV4, pump 1–2, MV1, flow meter.
- How MV1 is finally wired (relay vs Tuya Wi-Fi).
- Soil sensor model and number of ESP32 nodes.

## Known issues / cautions
- Pi had a brown-out reboot on 2026-11-29 – check the power supply.
- Pi shell history may still contain the alpha token – clear it.
- `rayyeport` is not yet registered on production; do that before the new heartbeat targets it.
- Pi `.env` points at production; alpha runs use command-line overrides only.
