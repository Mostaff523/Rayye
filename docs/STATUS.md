# Rayye – Status

_Last updated: 2026-12-01 (laptop bench session: firmware 0.3.0 on the real Mega + relays; backend alpha.4 deployed + edge cloud run against it)_

## Where things stand
- **Hardware:** all components in hand; hands-on build almost finished.
- **Backend:** repo is at v0.4.0-alpha.4 – the v0.4 API (contract in `docs/ARCHITECTURE.md`,
  "Cloud API v0.4"): actuator registry SV1–SV4/P1/P2/MV1 (state = what the Pi reports), command queue
  (`water_zone`, `stop_all`, `set_actuator`, `reset_lockout`; Pi polls GET, ACKs by POST; TTL 120 s),
  idempotent telemetry batches (dedupe on Pi record id), Firebase ID-token auth for app routes
  (UID allowlist, fail closed). Cloud `tick()` stays monitoring-only. 70/70 tests pass.
  **Deployed 2026-12-01:** VM alpha container `rayye-alpha` (127.0.0.1:8001) now runs `rayye-api:0.4.0-alpha.4`
  (same volume `rayye-alpha-data` + token; `RAYYE_FIREBASE_PROJECT_ID=rayye-4de2f`; UID allowlist from `~/rayye-alpha.uids`);
  `/health` OK. Rollback: image `rayye-api:0.4.0-alpha.2` is still on the VM; build source left in `~/rayye-build-alpha4` on the VM.
  **The deployed image was built with the cloud `duration_s` cap lowered 1800 -> 600 s (= Pi `max_run_s`)**: `MAX_RUN_S` in
  `backend/app/control.py` (+ test, ARCHITECTURE ranges) - that change was made in the deploy worktree
  (`claude/deploy-backend-alpha-4-682688`), so the repo copy must pick it up or it drifts from the deployed image.
  Production (`rayye-api`) still runs 0.3.2 – checksum matches the repo.
- **Edge (Pi `rayyeport`):** heartbeat works end to end Pi → SSH tunnel → alpha:
  health check + `POST /devices/{id}/heartbeat`, `last_seen` recorded.
  One-shot HTTP retry added for the uvicorn keep-alive race.
- **Edge decision-maker:** `edge/edge/main.py` (2026-11-30, PR #3; PROTO=2 on 2026-12-01) – runs in
  SIMULATION_MODE only. Requires PROTO=2 (firmware 0.3.0) and refuses older Megas.
  Follows the confirmed hydraulic layout (HARDWARE.md): source SV1 (water) or SV2 (fert) + zone SV3/SV4
  + MV1 open → P1; Pi-ended run: P1 + P2 off → 1 s → valves off → MV1 closed. Lockout/shutdown use
  ALLOFF (Mega safe order); while STOPPING=1 the Pi sends no SETs, `NAK BUSY` = wait, not an error.
  Hard interlocks in `interlocks.py`
  (never SV1+SV2; P1 only with exactly one source, MV1 open, ≥1 zone valve), checked before every
  SET and on every Mega STATUS (breach → P1 off + lockout). Zone moisture = mean of its 2 sensors.
  Stops on tank empty, rain, missing sensors, link down; **lockout** (manual reset) on interlock
  breach, no flow, Mega MAXON, MV1 failure, 3 Mega reboots/link losses in 10 min. Hooks left for
  the open rules: `tank_empty()`, `select_source()`, `refill_wanted()` (P2 never runs yet).
  `python -m tests.check_main` 26/26 pass (virtual time; every run also checks that no valve closed
  with a pump on or < 1 s after a pump stop); live runs pass against the Python sim and the firmware
  0.3.0 `mega_sim` (normal + Pi stall); a 0.2.0 build is refused. Not yet: systemd unit, real sensors (ESP32), real MV1.
- **Edge cloud client (API v0.4, `edge/edge/cloud.py`, 2026-12-01):** with `--cloud`, two threads next to the
  heartbeat: **command poller** (`GET /devices/{id}/commands` every 5 s) and **telemetry uploader**
  (`POST .../telemetry/batch` every 10 s, <= 500 records). Run against alpha 0.4.0-alpha.4 on 2026-12-01
  (laptop standing in for the Pi, SIMULATION_MODE, DEVICE_ID=rayyeport): heartbeat `last_seen` fresh, 121 telemetry
  records stored (121 distinct ids; actuator_state 46, soil_moisture 32, event 19, tank_level 16, flow 8), all 7 actuators
  reported `off`. **Command path verified 2026-12-01:** `POST /commands` with a real Firebase ID token (UID allowlist) -> 201;
  edge polled it within ~5 s, ran `water_zone` (zone 1, water, 60 s) and ACKed `done` ("run started"); cloud telemetry shows
  SV1 on, SV3 on, P1 on, MV1 on, then P1 off -> +1.0 s SV1/SV3 off -> MV1 off (run ended early: simulated water tank hit the 15 % empty
  placeholder). A command queued while edge was not polling just expired (`delivery_count` 0). Also: `stop_all` ACK `done` (stopped a
  running zone, P1 off -> +1.0 s valves off -> MV1 off); `set_actuator` SV3 on 15 s ACK `done`, auto-off at 15.15 s; `set_actuator` P1 ->
  ACK `rejected` ("P1 only runs inside a zone run"). Token helper: `backend/tools/get_firebase_id_token.py` (ID token -> `%USERPROFILE%\.rayye\firebase_id_token`,
  valid ~1 h); `backend/tools/queue_water_zone.py` queues one 60 s zone-1 `water_zone` through a tunnel to alpha.
  NOT yet verified: real Pi, Flutter app using the API, `reset_lockout`, `set_actuator` interlock refusals (e.g. SV1+SV2),
  `stop_all` on a commanded run. `python -m tests.check_cloud` 24/24 pass (fake API client).
  - Commands: the poller thread hands each command to the control thread (`Controller.submit_command`);
    the id is stored in the edge SQLite (`commands` table) BEFORE it runs. A command that returns un-ACKed is only
    re-ACKed with its stored result; one found started-without-result (Pi died mid-command) is ACKed `failed`, never re-run.
    ACK 404/409 = stop re-sending. `water_zone` = commanded run (duration_s, source; ignores wet soil, but tank-empty/rain/
    lockout/no-flow/interlocks still decide; ACK `done` = run started, not finished; > Pi `max_run_s` 600 s -> `rejected`).
    `stop_all` = stop run + manual outputs in the safe order. `set_actuator` = timed manual output for SV1-4 / P2 only
    (hard interlocks checked; **P1 and MV1 are refused** - they only run inside a zone run). `reset_lockout` clears it.
  - Telemetry: controller writes records to the SQLite `outbox` (soil_moisture, tank_level, flow every 30 s;
    actuator_state on change incl. MV1; every event, lockout carries `alert: actuator_failure`). Ids `<edge uuid>-<row id>`
    (uuid in settings, created once). Rows are marked synced only after HTTP 200; `rejected` ids are settled + logged;
    a 422 halves the batch until the poison record is isolated and dropped. No HTTP retry of POSTs added.
    Tank ids sent: `tank-water`, `tank-fert`; node ids `esp32-1/2`. `litres_total` counts since edge start.
- **Firmware:** Mega 0.3.0 – serial protocol **PROTO=2** (`docs/SERIAL_PROTOCOL.md`): adds the safe
  shutdown order (pumps OFF → 1 s → valves → master) for ALLOFF, watchdog and max-ON.
  Compiles with arduino-cli (6.7 KB flash); host test 80/80 pass; `tools/bench_test.py` passes
  against the Mega simulator (`host_test/mega_sim.cpp`). 6-ch relay board confirmed active-LOW (2026-12-01); 1-ch master still to verify.
  **Real-board bench 2026-12-01** (laptop as Pi, Mega on COM3, 6-ch relays, no loads): uploaded 0.3.0;
  `tools/bench_test.py` **34/34 pass**. Timed checks: `ALLOFF` → pump off +14 ms, valves + master off +1045 ms,
  `SET P1 1` during stop = `NAK BUSY`; link watchdog trips ~3.0 s after the last command, pump off +10 ms
  after `EVT WATCHDOG ALLOFF`, valves + master +1042 ms, `TRIPS=1`. ESP32 not started.
- **App:** Flutter 1.2.0, fully simulated (Random + 4 s timer). Firebase auth works.
  2026-12-01 (API prep): Supabase, cloud_firestore, firebase_analytics, sqflite, path, path_provider removed; Dart SDK
  constraint `>=3.4.0 <4.0.0` (builds on Flutter 3.41.5: `flutter analyze` 0 errors/warnings,
  13/13 tests, debug APK builds). Screens use the abstract `IrrigationService`; `main.dart` provides
  `SimulatedIrrigationService` – swap in an API implementation there. Next: `ApiIrrigationService`
  (Firebase ID token → backend).
- **Repo:** restructured into `app/ backend/ edge/ firmware/ docs/` (2026-11-30).

## Next tasks
1. ~~Copy the edge code from the Pi into `edge/`~~ done 2026-11-30 (offline tests pass).
2. ~~Build + deploy backend 0.4.0-alpha.4 to the alpha container~~ done 2026-12-01. Next: run the edge `--cloud`
   client on the real Pi through its tunnel, and use the token helper for app-route tests.
5. Edge client for the v0.4 API: command poller (remember executed IDs, ACK each), telemetry batch
   uploader (record id `<edge-db uuid>-<row id>`, mark synced only after 200).
6. Flutter: send the Firebase ID token; actuators / commands screens against the real API.
3. ~~Write `edge/main.py` decision-maker~~ done 2026-11-30 (simulation). Next for edge: systemd unit,
   run it on the Pi against the real Mega (`python -m edge.main --port /dev/ttyACM0`).
   Laptop stand-in done 2026-12-01: `python -m edge.main --port COM3 --duration 120` (simulated sensors x30,
   no cloud) – Z1 run (SV1+SV3+P1) and Z2 run (SV1+SV4+P1) on the real relays, pump-first stops, clean shutdown.
4. ~~Bench test of the Mega~~ done 2026-12-01 on the real relay board (see Firmware). Next: 1-ch master relay
   polarity, then a longer soak run (e.g. 30 min) to count dropped serial replies (see cautions).

## Waiting on Mostafa
- Active-LOW/HIGH result for the **1-ch** master relay (`MASTER_ACTIVE_LOW`, assumed true). 6-ch confirmed active-LOW.
- Confirm **P2** = submersible pump in the simulated well, refilling the water tank (assumption),
  and when it should run (`refill_wanted()` hook in `edge/main.py`; P2 never runs until then).
- **Tank-empty rule** for the ultrasonic tank sensors: activation logic, thresholds, one sensor per
  tank? Hook `tank_empty()` in `edge/main.py` – placeholder: < 15 % (or no reading) = stop / block P1.
- **Fertigation trigger** (when to use SV2 instead of SV1). For now manual (`--source fert`) or by
  hour (`--source schedule --fert-hours 6,18`); hook `select_source()`.
- **Further interlocks** beyond the 4 hard ones in HARDWARE.md (e.g. P2 vs water-tank level).
- Flow meter YF-S201C: bucket-test calibration of pulses per litre (450 used until then).
- Valve and pump voltages/currents (relay contact rating, supply sizing).
- Mega pin for SV1–SV4, pump 1–2, MV1, flow meter.
- MV1: paired in the Tuya app. `edge/mv1_tuya.py` is a SIMULATED placeholder (final interface);
  real tinytuya driver needs the local key from the wizard (devices.json, Pi only).
- Soil sensor model (2 per zone, 2 ESP32 nodes – confirmed) and dry/wet calibration.

## Known issues / cautions
- Pi had a brown-out reboot on 2026-11-29 – check the power supply.
- Bench 2026-12-01: the Mega's USB serial **locked up once** (USB still enumerated, no replies, bootloader no sync;
  fixed by replugging USB) right after 4 relays were on. Also one truncated `STATUS` reply and one unanswered
  `PING` (edge retry recovered) in ~6 min. Suspect relay coil current on the Mega/USB 5 V – power the relay coils
  from a separate 5 V supply (JD-VCC jumper off, coil supply GND to JD-VCC GND only – not tied to Mega GND, so the optocouplers keep them isolated) and recheck. The first upload after plugging in
  also timed out once (second try OK).
- Edge status line prints `LINK DOWN` after a normal shutdown (port already closed) – cosmetic.
- Pi shell history may still contain the alpha token – clear it.
- `rayyeport` is not yet registered on production; do that before the new heartbeat targets it.
- Pi `.env` points at production; alpha runs use command-line overrides only.
