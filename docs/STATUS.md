# Rayye – Status

_Last updated: 2026-12-01_

## Where things stand
- **Hardware:** all components in hand; hands-on build almost finished.
- **Backend:** repo is at v0.4.0-alpha.3 – cloud `tick()` is now monitoring-only (alerts + session
  timeouts, never starts watering). 22/22 tests pass. Not yet built/deployed: the VM alpha container
  (`rayye-alpha`, 127.0.0.1:8001) still runs v0.4.0-alpha.2.
  Production (`rayye-api`) still runs 0.3.2 – checksum matches the repo.
- **Edge (Pi `rayyeport`):** heartbeat works end to end Pi → SSH tunnel → alpha:
  health check + `POST /devices/{id}/heartbeat`, `last_seen` recorded.
  One-shot HTTP retry added for the uvicorn keep-alive race.
- **Edge decision-maker:** `edge/edge/main.py` written (2026-11-30) – runs in SIMULATION_MODE only.
  `mega_link.py` = PROTO=1 client (SERIAL_PROTOCOL §6), `mega_sim.py` = Python Mega + plant-bed model.
  Dry → MV1 open → SV → pump; wet / 10 min / unsafe → pump off → 2 s → SV off → MV1 closed.
  Stops on low tank, rain, missing sensor, link down; **lockout** (manual reset) on no flow, Mega MAXON,
  MV1 failure, or 3 Mega reboots/link losses in 10 min. Offline check `python -m tests.check_main`
  15/15 pass (virtual time); live runs pass against the Python sim and the C++ `mega_sim` (incl.
  Pi-stall → Mega watchdog → restore). Not yet: systemd unit, real sensors (ESP32), real MV1, cloud commands.
- **Firmware:** Mega 0.3.0 – serial protocol **PROTO=2** (`docs/SERIAL_PROTOCOL.md`): adds the safe
  shutdown order (pumps OFF → 1 s → valves → master) for ALLOFF, watchdog and max-ON.
  Compiles with arduino-cli (6.7 KB flash); host test 80/80 pass; `tools/bench_test.py` passes
  against the Mega simulator (`host_test/mega_sim.cpp`). Relays assumed active-LOW.
  **Not yet run on a real board** (LED bench test next). ESP32 not started.
- **App:** Flutter 1.2.0, fully simulated (Random + 4 s timer). Firebase auth works.
  Supabase initialised but unused.
- **Repo:** restructured into `app/ backend/ edge/ firmware/ docs/` (2026-11-30).

## Next tasks
1. ~~Copy the edge code from the Pi into `edge/`~~ done 2026-11-30 (offline tests pass).
2. Build + deploy backend 0.4.0-alpha.3 to the alpha container (replace alpha.2).
3. ~~Write `edge/main.py` decision-maker~~ done 2026-11-30 (simulation). Next for edge: systemd unit,
   run it on the Pi against the real Mega with LEDs (`python -m edge.main --port /dev/ttyACM0`).
4. LED bench test of the Mega: `python firmware/mega/tools/bench_test.py COM5` (README steps).

## Waiting on Mostafa
- Active-LOW/HIGH result for the 6-ch and 1-ch relay boards (sets `RELAY6_ACTIVE_LOW` / `MASTER_ACTIVE_LOW`;
  firmware assumes active-LOW for now).
- Which pump is P1 and which is P2 (distribution / submersible) – needed for the edge name map.
- Zone map for `edge/main.py` (proposed: Field A = SV1 + sensor SM1, Field B = SV2 + SM2, pump P1,
  MV1 = main line; SV3/SV4/P2 unused) and the flow meter's pulses per litre (450 assumed).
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
