# Rayye – Status

_Last updated: 2026-12-22 (see "Hardware 2026-12-22" first bullet below; see "Go-live 2026-12-21" below; the rest of this paragraph is the 2026-12-12 state). **Verified 2026-12-12 on real hardware (Pi + Mega, relay coils, no loads, simulated sensors and MV1):** Mega flashed with firmware 0.3.0 and linked to the Pi (`FW=0.3.0 PROTO=2`); `rayye-edge` runs as a systemd service (stop path and SIGKILL restart checked, the Mega's link-watchdog LED goes fast); the Pi heartbeats ONLINE to alpha through `rayye-alpha-tunnel` and applied the cloud thresholds; relay coils click (reported by Mostafa). Details and gaps: "Pi bring-up 2026-12-12". Verified 2026-12-06: backend alpha.6 deployed to alpha (`/health` 0.4.0-alpha.6; the alerts and thresholds routes answered with a real Firebase ID token); the new app (fresh login, dashboard, Refill / Stop refill, manual control, alerts Clear, thresholds) tried on a real phone against alpha.6, reported OK by Mostafa (no per-step figures recorded). Everything else in the repo is offline-tested. Not done yet: Rayye ESP32 sketch on a board, real sensors, real MV1, loads on the relays, any water, production deploy. The 2026-12-12 Pi session changed no repo files; backend alpha.7 and the App Advice card (both 2026-12-11) are committed and pushed (not deployed / not tried on a phone)._

## Where things stand
- **First live run with water and powered pumps (2026-12-25 afternoon, planning chat; from Pi journal screenshots and Mostafa's report):** backend 0.4.0-alpha.9 healthy on alpha and production; app installed with the refill-level screen; the Pi loaded levels set in the app (30/80).
  - Seen in the journal: automatic zone runs stopping on wet soil (zones 1 and 2); P2 auto refill ON at 23 % and OFF at 82 %. Mostafa reported everything working; water delivered per zone and tank readings against a ruler were not recorded.
  - **Open: flow meter.** No-flow lockouts at 0.4 and 0.2 L/min. The later runs used `--bench` (dry-run protection OFF). Bucket-test the meter before relying on it.
  - Demo-only edits may remain on the Pi and are NOT in the repo: `soak_s`, `min_flow_lpm`, `flow_grace_s` in `~/rayye/edge/main.py` (a full copy of `edge/` undoes them).
  - Open: the app has no Reset lockout button (backend and Pi accept `reset_lockout`); tank refill 23 -> 82 % in 29 s is unexplained (check for splashing).
- **Water tank refill levels from the app (2026-12-25, backend + edge + app session; laptop tests only, uncommitted, not deployed, not on the Pi or phone):** the app can change where P2 starts (15-50 %) and stops (40-95 %, at least 20 above start); 20 / 80 until someone saves. Contract: ARCHITECTURE "Water tank refill levels".
  - Backend: `GET/PUT /devices/{id}/refill-levels` (records who and when, writes an event), also sent in `GET /devices/{id}/config`; new table `refill_levels`, created at start. Version string still 0.4.0-alpha.8: raise it when deploying.
  - Edge: applied like the zone thresholds and kept in SQLite. Tested that `--no-refill`, the Stop hold, the 300 s cap + rest and the 15/25 % tank-empty rule are not changed by it. Levels from the cloud win over `refill` in the Pi's `data/ble_nodes.json`.
  - App: Tanks screen -> "Refill levels" opens "Water tank refill". Simulated mode now refills by itself at 20 % and stops at 80 % (was: by hand only, up to 90 %).
  - A start level of 25 % or more closes the known 20-25 % gap (next entry).
  - Tests: backend pytest 198/198 (19 new); check_cloud 42/42 (5 new), check_ble 21/21 (1 new), check_main 60/60, check_service 8/8, check_soil_sleep 25/25, check_behaviour 13/13; storage, sync, simulator, heartbeat pass; `flutter test` 198/198 (16 new); `flutter analyze` the same 9 infos.
  - Next: deploy the backend, copy `edge/` to the Pi, build the APK (any order works; until the backend is deployed the screen says the server does not support it). Then save new levels and look for "refill 20/80 -> ..." in the journal, pumps unpowered.
- **Refill levels 20 % -> 80 % (2026-12-25, planning chat; laptop tests only, uncommitted):** edge defaults, example config, sim and tests changed. check_main 60/60, check_ble 20/20, check_behaviour 13/13, 300 sim runs pass all 8 checks. Known gap: after dropping below 15 %, a tank at 20-25 % is blocked and starts no refill (tank-empty rule unchanged). Also new: `edge.manual_sim` (laptop) and `edge.manual_real` (typed values on the real Mega, pumps unpowered).
- **Edge: Stop holds automatic watering and refill for 15 min (2026-12-25, edge session; laptop tests only, NOT on the Pi, uncommitted):** every `stop_all` blocks automatic runs in all zones and the automatic P2 refill for 15 min (`Settings.stop_hold_s`), also if nothing was running; a second Stop starts the 15 min again. App commands (water, fertigate, refill, manual) still work and do not end the hold.
  - Kept across a restart (end time in SQLite, `stop_hold_until`; never more than 15 min even if the Pi clock went back). Start, restart and end are in the journal ("Stop hold ..."); the status line shows `STOP HOLD n s`. The refill hold was 10 min and lost on a restart before; it is now the same hold.
  - `behaviour_sim` now uses refill start 25 % (= the code default). 300 runs (seeds 2512-2811): all 8 checks pass, including `stop_all` and two new ones, no automatic watering / no automatic refill for 15 min after `stop_all`. With the hold turned off the `stop_all` check still fails at the same seeds as before.
  - Tests: check_main 60/60 (7 new), check_behaviour 13/13, check_cloud 37/37, check_ble 20/20, check_service 8/8, check_soil_sleep 25/25; storage, sync, simulator, heartbeat pass.
  - Next: copy `edge/` to the Pi; bench: Stop in a dry zone, restart the service during the hold, see "Stop hold kept after the restart".
- **Edge: actuator behaviour simulation (2026-12-25, edge session; laptop only, live controller unchanged, uncommitted):** `python -m edge.behaviour_sim` (in `edge/`) runs the real controller, interlocks, Mega protocol and BLE decoding on random soil and tank values in virtual time: timeline, checks over many seeds, bench table. Settings 30 / 55 %, tank 15 / 25 %, refill start 20 % (now 25 %).
  - 300 runs of 30 simulated minutes (seeds 2512-2811): interlocks, pumps-before-valves, 3 s lead and no run from an empty or missing tank all pass. **`stop_all` check failed in some runs (fixed the same day, see above):** if a zone is dry and not resting, automatic watering starts again at once (stopping a refill: same moment; stopping a run: 1.6 s later).
  - **Refill start:** the code default and `ble_nodes.example.json` are 25 %; 20 % would need `refill.start_at_pct` in the Pi's `data/ble_nodes.json` (Mostafa then decided to stay at 25 %). With 20 %, a water tank at 20-25 % after a Pi start (or a stopped refill) is blocked for P1 and no refill starts; 25 % does not have this gap.
  - Also seen: a manual valve stays open past its time while P2 runs; "P2 off" is answered `done` during a refill but P2 keeps running; P2 switched on by hand ignores the 90 % stop; a commanded run starts in a zone with no soil reading (differs from the 2026-12-24 decision, which is simulation only); after any Stop automatic refill waits 10 min.
  - Tests: check_behaviour 10/10 (new), check_main 53/53, check_ble 20/20, check_service 8/8, check_soil_sleep 25/25.
  - Next: the 8 bench actions (`--part table`) on the hardware, pumps unpowered.
- **App: "Fertigate" button per zone (2026-12-25, app session; laptop tests only, uncommitted, not on the phone):** on the dashboard zone card and the zone screen; asks for confirmation (zone, fertigation tank, 60 s), sends `water_zone` with `source:"fert"` (the water button still sends `"water"`). While running the app says "Fertigating…" in purple and the zone's pump button stops it as before; a Pi rejection shows its reason. Simulated mode does the same. Watering has no duration picker today, so both are fixed at 60 s. `flutter test` 182/182; `flutter analyze` 9 deprecation infos. No edge or backend change.
  - From reading `edge/edge/main.py` (not run): a commanded fert run ignores soil moisture and runs the full time unless stopped by stop_all, rain, the fert tank rule, lockout / no flow or link loss. Cloud run history gets no water / fertigation entry from the Pi (ARCHITECTURE "Fertigation due").
  - Next: build the APK, then on the phone check the button, confirmation and a rejection; with the Pi, see SV2 (not SV1) switch.
- **Edge: cloud outages visible in the journal; MV1 cleaned out of backend and app (2026-12-24, cleanup session; laptop tests only, uncommitted, not deployed, not on the Pi):**
  - Failed command polls, telemetry uploads and config polls were logged at debug level only; failed ACKs gave a warning on every poll. All four now log one WARNING with the reason, a reminder every 5 min and one INFO line on recovery with the duration (ARCHITECTURE "Edge behaviour"). urllib3's warning per retried request is hidden unless `-v`. Tokens are removed from error texts.
  - The cause of the 2026-12-24 stretch without app commands is still **open**. If it happens again, look at `journalctl -u rayye-edge | grep "Command polls"`; no such line means the polls were succeeding.
  - MV1: gone from the backend's actuator list, app texts, comments and tests. The old database row and MV1 history stay, and MV1 records from a Pi on older code are still accepted. No app release is needed for it. The backend version string is still 0.4.0-alpha.8: raise it when deploying.
  - Tests: check_cloud 37/37 (6 new), check_main 53/53, check_ble 20/20, check_service 8/8, check_soil_sleep 25/25, the other offline edge checks pass; backend pytest 179/179 (2 new); `flutter test` 169/169; `flutter analyze` the same 9 infos. Also one run of `edge.main --cloud` against a stub server on the laptop, stopped and restarted.
  - Next: copy `edge/` to the Pi and restart the service, stop the cloud link for a minute and check the journal; deploy the backend with the next version.
- **App: per-sensor readings + "Check moisture" (2026-12-24, app session; on Mostafa's phone ~22:40: no soil node running, it showed no reading and "last reading 7 h ago" (reported); "Check moisture" not yet confirmed):** the zone screen has a "Soil Sensors" card: each sensor (zone 1 SM1A/SM1B, zone 2 SM2A/SM2B) with moisture % and age; no reading, or older than 11 min, is marked. "Check moisture" sends nothing to the Pi: it reloads every 5 s until a later reading arrives, and after 6 min says none arrived. Uses `GET /zones/{id}/telemetry` (no backend change). Sim mode shows sample readings. `flutter test` 169/169 (10 new in `app/test/sensor_readings_test.dart`); `flutter analyze` the same 9 infos.
  - The zone moisture gauge (zone screen and dashboard cards), status colour and average now show "No reading" / "—" when the cloud sends no fresh mean, instead of keeping the last value. The cloud's limit is 16 min (all the zone's sensors), so the gauge can lag the card's 11 min mark.
  - **Reading time:** the age shown is since the Pi queued the value, not since the sensor measured it: the live edge code stamps it at each 5 s snapshot (queue and upload are each every 5 s, `telemetry_s` in the repo; the copy on the Pi was not checked), and a value may be up to 60 s old by then. `soil_sleep.py` (not loaded yet) stamps the measurement time, one record per new reading.
- **Edge: 15 s limit while watering, simulation only (2026-12-24, edge follow-up session; laptop only, uncommitted; live controller unchanged):**
  - While the valves open and P1 runs, a soil or tank reading older than 15 s stops the pump (was 60 s), automatic and commanded runs. Idle limits unchanged (soil 660 s, tanks 60 s). This replaces the 60 s in the next entry.
  - Added because of it: a run starts only with a tank level at most 10 s old, else it waits. Without this, a 15-60 s old level would open the valves, stop again before P1 and block the zone for the 15 min soak.
  - Confirmed by Mostafa: cancel after 330 s, and no P1 without a working soil sensor in the zone (both now tested).
  - Tests: check_soil_sleep 25/25, 11 simulation cases pass. With 30 % of single packets lost (assumed) the oldest reading was about 3 s and nothing stopped falsely; false stops began near 90 % loss. Real packet loss on the Pi is **not measured**.
  - Open: applying 15 s to the live tank limit (Mostafa's choice). First measure real tank-reading gaps on the Pi with P1 and the relays on, since both nodes dropped out during the 2026-12-24 demo.
- **Edge: sleeping soil node simulated (2026-12-24, edge session; laptop only, not run on the Pi, uncommitted; no firmware or live change):**
  - `python -m edge.soil_sim` runs 9 cases (24 h day, run requested while asleep, missed wakes, silent node, lost stay-awake, node reboot, threshold crossed between wakes, check moisture, Pi restart): 26.4 simulated hours in 17 s, all pass. It uses the real controller, interlocks, Mega link, BLE decoder and tank rules; only the node, radio, Mega and plant are simulated. It proves the logic, not the radio or the battery.
  - The Pi's new rules are in `edge/edge/soil_sleep.py`. `edge.main` and the service do not load it, and there is no switch for it yet (there is no real way to send "stay awake").
  - Tests: check_soil_sleep 18/18 (new); check_main 53/53, check_cloud 31/31, check_ble 20/20, check_service 8/8; storage, sync, simulator, heartbeat pass.
  - Defaults chosen, for Mostafa to confirm: "stay awake" is valid 30 s and is repeated, so a dead Pi lets the node sleep within about 30 s; a requested run that gets no answer is cancelled after 330 s; with a silent node a **commanded** run also stops after 60 s (today it would go on); no P1 without at least one working soil sensor in that zone.
  - Firmware needs: the advert counter must be kept in RTC memory (otherwise the Pi drops every wake as a repeat), a new advert format 3 with "seconds awake left" and a shorter name or none, and the OTA window only after a real power-on.
  - Next: run it on the Pi from `~/rayye-sim`; then a bench test of the Pi advertising "stay awake" while it scans.
- **Backend 0.4.0-alpha.8: weather forecast (2026-12-24; deployed to alpha and production ~21:50, verified):** On the VM: alpha `/weather` returned `stale:false`, 3 days, today 25.6 °C vs usual 20.1 (`hot:true`); production `/health` returns 0.4.0-alpha.8 (old containers kept as `rayye-alpha-alpha7` and `rayye-api-alpha7`). Production `/weather` was seen through the app's card. The Pi route is not tried. `GET /weather` (app) and `GET /devices/{id}/weather` (Pi) as in ARCHITECTURE "Weather forecast". Information only, no watering change, no DB change, no new package.
  - New `backend/app/weather.py`; location from optional `RAYYE_WEATHER_*` env settings (default Port Said). Forecast cached 1 h, usual maximum kept until its date passes; both in memory, so a restart fetches again. `usual_max_c` can be null on the first call after a start (the archive loads in the background).
  - Tests: pytest 177/177 (135 + 42 new, Open-Meteo faked). One laptop run against the real Open-Meteo: 200 in 1.9 s, usual maximum 19.9-20.1 °C.
  - Deploy done (RUNBOOK "Deploy backend 0.4.0-alpha.8"). App card credits Open-Meteo (CC BY 4.0).
- **App: weather forecast card (2026-12-24; APK with `RAYYE_BACKEND=api` installed on the phone, card shows the forecast, reported by Mostafa):** dashboard card (today + 2 days: icon, max °C, rain chance; "Rain expected" and "Hot: +x °C above usual" marks; fetch time; stale / unavailable states; Open-Meteo credit) reading `GET /weather` through `IrrigationService.loadWeather`; reloads at most every 10 min (1 min after a failure). In sim mode it says no forecast. `flutter test` 159/159 (15 new in `app/test/weather_test.dart`); `flutter analyze` the same 9 deprecation infos. Not tried against a real backend or a phone; needs the backend's `/weather` deployed.
- **2026-12-24 demo run (planning chat; Pi journal screenshots and Mostafa's reports, no water checks):**
  - App to Mega: all four solenoids driven from the app (reported "all SVs worked"; journal shows SV1, SV3, SV4 timing off). SV3/SV4 relay channels not separately confirmed.
  - Both ESP32 nodes stopped being heard repeatedly while powered from the main supply that also feeds the relays; powered from the laptop they were read again. Cause not proven - **open** (measure the supply under relay load, or give the nodes their own supply).
  - One stretch where app commands (refill, SV1) never reached the Pi; it recovered; cause unknown - **open**. The Pi does not log failed command polls at normal level.
  - Mega USB link dropped once for 6 s (13:47) - **open**.
  - Zone run not completed (MV1 unreachable; MV1 then removed). Refill from the app not confirmed.
  - Pi `edge.service.env` was changed for the demo (`--no-refill` removed, `RAYYE_MV1=sim`); restore `--no-refill`.
- **Edge: MV1 removed, Python Mega matches firmware 0.4.0 (2026-12-24, edge session; offline tests only, NOT on the Pi, uncommitted):** decided by Mostafa: MV1 stays unpowered in the open position, so the main line is P1 -> flow meter -> SV3/SV4. This replaces every older MV1 note below.
  - Removed from `edge/`: `mv1_tuya.py`, `--mv1*` / `--tuya-devices`, the MV1 states, waits, lockouts, status text and `actuator_state` reports, and `tinytuya`. The other safety rules are unchanged; the "water path did not open in time" lockout still fires after 38 s in total (`Settings.path_timeout_s` 35 + the 3 s lead).
  - Old `RAYYE_MV1*` / `RAYYE_TUYA_DEVICES` lines in `edge.service.env` are ignored and named in the journal. A `--mv1` flag inside `RAYYE_ARGS` must be deleted (unknown flag, exit 2). A stored MV1 lockout still loads and can be reset.
  - `mega_sim.py` reports 0.4.0 and has the zone rule (`NAK NOZONE`, `EVT NOZONE P1`).
  - Tests: check_main 53/53, check_cloud 31/31, check_ble 20/20, check_service 8/8; storage, sync, simulator, heartbeat pass.
  - Next: confirm by eye that MV1 is open, copy the edge code to the Pi (also delete `~/rayye/edge/mv1_tuya.py` there), flash Mega 0.4.0. Backend, app and the other docs still mention MV1 (nothing breaks: the cloud keeps showing its last reported state).
- **Mega firmware 0.4.0: P1 zone interlock (2026-12-24, firmware session; on the board since 2026-12-24, the Pi reports FW=0.4.0; `bench_test.py` not run on it):** the Mega itself now refuses `SET P1 1` while SV3 and SV4 are both off (`NAK NOZONE`), and a `SET` that closes the last open zone valve under P1 switches P1 off first, then the valve straight after, with `EVT NOZONE P1`. PROTO stays 2; safe shutdown, max-ON and watchdog code unchanged. Includes the uncommitted SV3 = D25 / SV4 = D24 swap, so one reflash covers both.
  - Checked offline: host test 115/115, compiles for the Mega 2560 (6,968 B flash), `bench_test.py` 38/38 and `walkthrough.py` against the compiled firmware on the PC. `edge/` not edited: `check_main` 51/51, also with the rule patched into the Python Mega in memory. A refused `SET P1 1` gives a Pi lockout; the event gives a warning and the run is restored.
  - Next: flash 0.4.0, run `tools/bench_test.py` (expect 38 PASS; loads off). `edge/edge/mega_sim.py` still behaves like 0.3.0 and should mirror the rule. g++ (WinLibs) is no longer on the laptop; the host test was built with the Android NDK clang and run in WSL.
- **App: custom refill time (2026-12-24, app session, offline only):** Tank screen has a "type a time in seconds" field (1-300 s) beside the preset chips; anything else shows an error and disables "Refill tank" (no clamping). Same `refill_tank` command, no backend or edge changes. `flutter test` 144/144; `flutter analyze` 9 info-level deprecation notes, no errors or warnings. 360 x 640 checked in widget tests only; APK not built, not tried on a phone. Uncommitted.
- **App: fertigation tank level (2026-12-23, app session, offline only):** dashboard and tank screen show "Water" and "Fertigation" (`tank-fert` from `/dashboard`; "No reading" when there is no row); refill stays water-only. (Changed 2026-12-24: the last known level is now always shown with its age, greyed and marked "Old reading" after 1 minute; "No reading" only if there never was one. `flutter test` 173/173, reported by the app session; not tried on a phone.) `flutter test` 140/140; `flutter analyze` 9 info-level deprecation notes, no errors or warnings. APK not built, not tried on a phone. Uncommitted.
- **Tank settings chosen 2026-12-23 (Mostafa):** 0 % = 300 mm, 100 % = 60 mm (both tanks), water refill starts at 20 %. Command for the Pi's `data/ble_nodes.json` given; not yet confirmed applied. `--no-refill` still set.
- **2026-12-23 (planning chat, reported by Mostafa):**
  - Pi received both nodes by BLE (soil 4 channels, tanks 2); zone moisture from the soil node showed in the app (placeholder calibration). Edge args include `--sensors ble --ble soil,tanks`.
  - SM1A, SM1B, SM2B steady; **SM2A (GPIO 34) unstable (420-665)**, parked. Soil calibration not done.
  - Pi `data/ble_nodes.json` set to tanks empty 325 / full 80 mm; the app showed a water level change.
  - A test sketch read 5 cm on the laptop, so `TANK_MIN_MM` was lowered 200 -> 40 (then flashed: the Pi read water 7.2, 9.9 and 4.3 cm; ruler accuracy not reported). Real-water accuracy not tested; keep `--no-refill`.
- **ESP32 0.3.0 on hardware (2026-12-22, seen in the planning chat):** tanks node flashed over USB, joined Wi-Fi and opened its OTA window while readings continued (water 220-259 mm, fert 65535). Soil node: an OTA upload reached 100 % (helper output). NOT reported: soil readings after the upload, the advert-gap figure for either node, a tanks OTA upload, the Pi receiving the 4-channel packet. This replaces "compiled only" in the OTA entry below.
- **Hardware 2026-12-22 (Mega on the Pi, reported by Mostafa in the planning chat; no loads, pumps unpowered, no water):**
  - Mega reflashed from the laptop (COM3, firmware 0.3.0; avrdude from the Pi timed out). Relay power was fixed (5 V measured); the first `SET SV1 1` got `NAK BADARGS`, cause not established, but commands worked afterwards.
  - **Channel mapping (clicks, valves identified):** SV1 D22 = CH5 water tank, SV2 D23 = CH6 fertigation tank, SV3 D24 = CH4 zone 1, SV4 D25 = CH2 zone 2 (found swapped on 2026-12-23: now SV3 = D25 = CH2 zone 1, SV4 = D24 = CH4 zone 2 in firmware; reflash pending), P1 D26 = CH1, P2 D27 = the 1-ch relay. See HARDWARE.md.
  - **Phone app (edge running with the Mega, `--bench --no-refill --sensors ble --ble tanks`):** manual SV1-SV4 and P2 on/off worked, a zone run with P1 worked, Stop all worked (reported "yes to all"; times, relay-by-relay clicks and the 3 s lead were not measured).
  - **Decision (Mostafa): no master relay.** The 1-ch relay is the P2 relay.
  - **Open, found today:** the Pi reports undervoltage (`get_throttled=0x50000`) and the Mega's USB link dropped several times when relays switched (`Errno 5`, `can't set config`). **Not fixed.** The relay drop test (`pause` -> `EVT WATCHDOG ALLOFF`) was not finished because of it. Pi shut down afterwards until the ESPs and sensors are connected.
- **Go-live 2026-12-21 (evening; commands and outputs seen in the planning chat, phone test reported by Mostafa):**
  - **Backend alpha.7 built and deployed.** Image `rayye-api:0.4.0-alpha.7` built from `git archive HEAD` after pytest 135/135 and a clean `git status --short` (reported). **Alpha:** swapped from alpha.6 after a DB backup (`backup-before-alpha7.db`, 1.8 MB);
    `/health` = `0.4.0-alpha.7`, log clean, the 4 KB tables exist and are empty (0 rows), `GET /zones/1/recommendation` answers 200 (`advisory_only` true, `validated_data_available` false, `recommended` null). Rollback container `rayye-alpha-alpha6` is still on the VM.
    The final "thresholds and commands unchanged" re-check was not reported.
  - **Production (`rayye-api`) now runs 0.4.0-alpha.7** (was `rayye-backend:0.3.2`; bind mount `/srv/rayye-data`:/data, `RAYYE_DB=/data/rayye.db`, 127.0.0.1:8000, owner 10001 = the container user). DB backed up first (`backup-before-0.4.db`);
    Firebase project id + UID allowlist copied from alpha's env file; `RAYYE_DEPLOYMENT_TARGET=azure`. `/health` = 0.4.0-alpha.7 locally and at `https://rayye-api.italynorth.cloudapp.azure.com`. `rayyeport` registered (201). Old container kept as `rayye-api-0.3.2`.
    Incident: the rollback command was run by mistake right after a good deploy (production was back on 0.3.2 for about 2 minutes); 0.4 was put back and `/health` re-checked (local + public). No data change.
  - **Pi on production:** per-device token issued on production and installed as `~/rayye/.device_token` (copies on the VM deleted per the guide; the laptop copy delete was not confirmed). New edge code copied to the Pi (README step 1: includes the 3 s lead and the `RAYYE_ARGS` quoting fix); `edge.service.env` now `RAYYE_CLOUD=production` + `RAYYE_PROD_URL`, still `RAYYE_ARGS="--bench --no-refill"`, MV1 simulated, sensors simulated.
    Journal: `token file: .device_token`, `Cloud heartbeat: ONLINE` every 30 s for 5+ minutes, no 401/403; stored cloud config (Z1/Z2 30/55) loaded. `check_main` / `check_service` on the Pi were not reported.
  - **The Mega was NOT connected to the Pi** (journal: `Mega connect failed ... [Errno 2]`, `LINK DOWN`), so the 3 s lead bench test, relay mapping and everything hardware is still open.
  - **Release APK built** (`flutter build apk --release --dart-define=RAYYE_BACKEND=api`, 50.8 MB, 493 s) and installed on the phone. **Phone test on mobile data (no laptop tunnel, no adb reverse), reported by Mostafa, no per-step details:** dashboard showed Online; manual control returned "Mega link down" (expected: no Mega); the other screens opened without errors.
    Not tested: login from scratch, alerts and thresholds actions, a run that actually switches a relay.
  - While sensors are simulated the Pi uploads fake readings to production too (zones about 27 % / 38 %, tanks 60 % / 80 %).
  - **Tanks node on real hardware (2026-12-21 21:40-21:55, seen in the planning chat; the first real sensor data on the Pi):** the tanks ESP32 (COM4, build flag `-DRAYYE_NODE=3`) was flashed with the new firmware (1,089,504 B written, hash verified); serial showed `esp32-3 fw 0.2.0 role TANKS`, `advert 27 of 31 bytes`, water a = 282 / 273 / 273 mm, fert b = 65535 (invalid: the fert sensor is not connected yet).
    A bleak scan on the Pi showed `esp32-3 fmt 1 role 2 node 3 seq 86 ch [273, 65535] rssi -65`. The Pi edge was switched to `RAYYE_ARGS="--bench --no-refill --sensors ble --ble tanks"` (soil stays simulated): journal `sensors: BLE tanks (rest simulated x30)`, status line `tanks water 93%` (273 mm with the placeholder calibration), later `100%` after the sensor was moved closer; the phone showed the reading (reported by Mostafa, no value recorded).
    One dashboard "Offline" appeared right after the edge restart (about 37 s heartbeat gap) and cleared on an app refresh; the Pi heartbeats were ONLINE throughout.
    **Not done:** tank calibration (still the placeholders empty 600 / full 250 mm), the fert sensor, the 4-sensor soil node (not flashed), copying the new edge code (4-channel decoder) to the Pi (the Pi still runs the 20:3x copy, which handles the tanks node only).
  - **Tank geometry finding (2026-12-21):** the water tank is about 32 cm deep and the ultrasonic sits directly on top. The sensor treats anything under 200 mm as invalid (blind zone), so only the bottom ~10-12 cm of the tank is readable; a "full" tank would read invalid and then count as empty (blocks P1). Fix agreed in principle, not done: raise both sensors about 25 cm above the tank top (a bracket, wide opening), then expect empty about 570 mm and full about 280 mm, take the real values from the scan, and write them to the Pi's `data/ble_nodes.json` (`{"tanks": {"water": {"empty_mm": .., "full_mm": ..}, "fert": {...}}}`, loaded automatically). Mostafa's ruler points (0 % = 32 cm, 20 % = 21 cm, 100 % = 6 cm) were not on one line and are not used.
  - **Sensors (reported by Mostafa 2026-12-21, no numbers):** the BLE tests passed. **Final layout: 2 ESP32 boards - one for both tank ultrasonics, one for ALL soil sensors** (the old esp-1 / esp-2 per-zone design and the GPIO 36 note above are superseded). Pin plan given: soil signals on GPIO 32, 33, 34, 35 (36 and 39 spare), all ADC1, sensors on 3V3, shared GND, separate 1 A 5 V supply. Code changed 2026-12-21 (see "ESP32 nodes", 4-channel soil node; offline-tested only); the Pi's `data/ble_nodes.json` is not changed yet.
- **Hardware:** all components in hand; hands-on build almost finished.
- **Pi bring-up 2026-12-12 (Pi + real Mega, loads disconnected, simulated sensors and MV1; no repo files changed, nothing committed):**
  - **Done and seen:** `edge/deploy/README.md` steps 1-11 and 9-10 re-run. The Mega had **no Rayye firmware** (garbled stream at 115200); flashed `firmware/mega/rayye_mega`
    from the laptop with arduino-cli (`arduino:avr` core installed first; the Mega was COM3, the first upload to COM5 failed), `bench.py` showed `EVT BOOT UNKNOWN FW=0.3.0 PROTO=2`.
    Pi sees `/dev/serial/by-id/usb-Arduino__www.arduino.cc__0042_24238313635351910130-if00` (-> ttyACM0). User is in `dialout` and `bluetooth`.
    Dry run: `Mega link up (FW=0.3.0 PROTO=2 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW)`, full simulated Zone 1 and Zone 2 cycles, the Mega's reported outputs matched (`100110` = SV1, SV4, P1);
    the no-flow lockout fired 8 s after pump start with 0 L/min and a stored lockout survived a restart until `--reset-lockout`.
    `rayye-edge` and `rayye-alpha-tunnel` installed; `systemctl stop` -> "Shutting down: everything OFF", "Controller stopped (outputs OFF, MV1 closed)" (service was idle at that moment);
    `SIGKILL` while a run was active -> restarted after ~11 s, Mega link back up, no lockout; the Mega's L LED went to the fast blink after the kill (link watchdog fired, reported by Mostafa).
    Settings on the Pi (`~/rayye/edge.service.env`): `RAYYE_ARGS="--bench --no-refill"`, `RAYYE_CLOUD=alpha` (shared `.alpha_token`, no `.device_token` yet), `RAYYE_MV1=sim`.
    `rayye-alpha-tunnel` is enabled and active; `curl` through it: `{"status":"ok",...,"version":"0.4.0-alpha.6"}`; journal `Cloud heartbeat: ONLINE`; the stop point changed from 45 % to 55 %,
    so the cloud thresholds (low 30 / high 55) were applied (the "accepted" log line was not captured). `rayye-edge` is **not** enabled at boot (step 12 waits for the dry soak).
  - **Relays (Mostafa, reported):** the Mega powered the relay coils for a short click test, loads disconnected, and "all pumps and valves' coils worked". Which channel clicked for which app button and
    P1's channel (IN5, not on the manual screen) were **not confirmed**. The **master relay is not fitted** (its polarity is still untested) and no E-stop or hand switch is confirmed.
  - **Phone:** Online through the laptop (adb reverse + a laptop SSH tunnel using `rayye.backend_key.pem`) at ~16:52; Offline again when `adb reverse` was lost; the final state was not recorded.
  - **NOT verified:** the physical relay drop ~3 s after a kill with an output on; coils on the separate 5 V supply and the 30-min dry soak; ESP32/BLE sensors; MV1; flow meter; any water;
    the pin map (wired per the HARDWARE.md table as reported, not checked line by line); production.
  - **Issues:** (1) the Mega vanished from the Pi's USB bus once (`dmesg` `cannot reset (err = -71)`, then no events on plug-in); cause not found, it came back after a replug; watch for it and try another cable.
    (2) **README step 6 bug:** `. ./edge.service.env` in bash breaks on an unquoted `RAYYE_ARGS=--bench --no-refill` (`--no-refill: command not found`, so the flags are lost: no-flow check ON, refill ON);
    fixed on the Pi by quoting the value; **fixed in the repo 2026-12-18 (uncommitted):** README steps 5-6, the note and the
    command table, `edge.service.env.example` and the `service.py` docstring now use `RAYYE_ARGS="--bench --no-refill"`;
    `check_service` fails if any example value is more than one shell word (bash on the laptop: unquoted -> `--no-refill: command not found`, quoted -> both flags).
    (3) while sensors are simulated the Pi uploads fake moisture and tank readings to the alpha database (they show on the dashboard and feed the Advice card).
    (4) harmless warning: `RemoteDisconnected` retries on `/devices/rayyeport/commands`.
- **Funder (QUATTRONIX), as reported by Mostafa 2026-12-06:** they liked the progress, saw a self-built test setup running (visit date and what ran
  not recorded) and helped get an ESP32 running (the Rayye sketch itself is still not run on a board). Technical support only, no equipment or supplies.
  They will attend the delivery. **The 20 Dec date is not confirmed**: ask for a firm date.
- **Backend 0.4.0-alpha.6 (2026-12-06, committed; deployed to `rayye-alpha` the same evening; production still 0.3.2):** closes the API gaps behind the remaining
  app screens. Alerts: `GET /notifications?unread=&limit=&before_id=`, `GET /notifications/unread-count`,
  `POST /notifications/read-all {up_to_id}` (single `/read` now keeps the first read time). Thresholds:
  `GET/PUT /zones/{id}/thresholds` (only low/high, high-low >= 5, 409 for a plant-stage zone; switches nothing, queues nothing)
  and `GET /devices/{id}/config` for the Pi (content-hash `version`). Per-device tokens: table `device_tokens` (SHA-256 only),
  `backend/tools/issue_device_token.py issue|revoke|list` (token only to a new 0600 file; copied into the image), bound to
  their own `{device_id}`, refused on app routes and `POST /devices`; shared `RAYYE_API_TOKEN` unchanged. 103/103 pytest
  (79 + 24). Deploy + rollback guide for alpha and production: RUNBOOK "Deploy backend 0.4.0-alpha.6". Contract: ARCHITECTURE.
  **Deployed to alpha 2026-12-06 (RUNBOOK sections A and B steps 1-5):** `/health` = `0.4.0-alpha.6` (`deployment_target` alpha-test), startup log clean;
  with a real Firebase ID token `GET /notifications/unread-count` (60 unread, mostly stale `device_disconnected` alerts from earlier tests) and
  `GET /zones/1/thresholds` (low 30 / high 55, never updated) both answered. Rollback per RUNBOOK. **Not done:** the Pi's own device token
  (RUNBOOK B6-8, do it during Pi bring-up); the DB-backup output was not seen by the planning chat.
  **Edge follow-ups: done in the repo 2026-12-06 (offline tests only), see "Edge cloud config + device token" below.**
  Legacy `edge/sync.py` (`/setup`, `/zones`, `/devices`) is not used by edge.main or the service (only the manual
  `tests/check_sync.py`); it and `tests/check_api.py` would get 401 with a per-device token. **App follow-ups:**
  alerts screen + thresholds screen against these routes: done 2026-12-06 (see App).
- **Backend 0.4.0-alpha.7 (2026-12-11, committed and pushed; DEPLOYED to alpha and production 2026-12-21, see Go-live 2026-12-21):** advisory recommendation
  framework, read-only. Knowledge-base tables `kb_plant_stages`, `kb_fertigation`, `kb_soils`, `kb_sensor_calibrations` (additive,
  nothing seeded; every row has source / source_url / validated_by / validated_at / status, only `validated` rows are used),
  filled only by `backend/tools/import_knowledge_base.py` (CSV/JSON, all-or-nothing, unit checks, no source = rejected, templates
  with one refused EXAMPLE row in `backend/knowledge_base/`). Calculator `app/advisor_calc.py` (low = FC − p·AW, high = FC − 0.10·AW
  [placeholder margin], pluggable sensor conversion, "not convertible until calibrated" without a calibration), comparison, time-to-dry
  forecast (straight-line fit of the current drying cycle, R² confidence, "not enough data" < 6 points / 30 min), schedule-only
  fertigation-due estimate. `GET /zones/{id}/recommendation` (app auth) with `validated_data_available`; changes nothing (tested).
  **No crop, soil or calibration values exist yet**: waiting for the expert. Fert runs are only recorded as the edge event
  "Zone N: P1 ON from the fert tank" (see ARCHITECTURE "Recommendation"). pytest 135/135 (103 + 32). Contract: ARCHITECTURE. Deploy + rollback guide (alpha only) and the later knowledge import:
  RUNBOOK "Deploy backend 0.4.0-alpha.7" (written 2026-12-11, not run yet).
- **Backend (deployed state):** alpha runs v0.4.0-alpha.6 (see above); the text below is the alpha.5 state it grew from – the v0.4 API (contract in `docs/ARCHITECTURE.md`,
  "Cloud API v0.4"): actuator registry SV1–SV4/P1/P2/MV1 (state = what the Pi reports), command queue
  (`water_zone`, `stop_all`, `set_actuator`, `reset_lockout`, `refill_tank`; Pi polls GET, ACKs by POST; TTL 120 s),
  idempotent telemetry batches (dedupe on Pi record id), Firebase ID-token auth for app routes
  (UID allowlist, fail closed). Cloud `tick()` stays monitoring-only. 79/79 tests pass.
  **Deployed 2026-12-02:** `rayye-alpha` now runs `rayye-api:0.4.0-alpha.5` (same volume, token and `RAYYE_*` env); `/health` OK;
  P2 is `enabled` in the alpha actuator registry. Rollback: image `rayye-api:0.4.0-alpha.4` is still on the VM; build source in
  `~/rayye-build-alpha5`. **`refill_tank` test on alpha, 2026-12-02** (laptop edge, simulation; queued by script, not the app).
  - Verified: command accepted by alpha; ACK `done` ("refill started: P2 for up to 60 s (stops at 90%)"); P2 on, then off after
    22.8 s (water 67 % -> 90 %); stop reason "water tank full (90% >= 90%)"; refused during a zone run ("zone 2 run in progress
    (running); no refill during a run") and with the tank full ("water tank already full (90% >= 90%)"), both ACK `rejected`.
  - App button on a real phone verified 2026-12-02 ("Refilling…" shown). Not verified on alpha: `stop_all` during a refill; the automatic 25 % trigger. Also not run:
    the 300 s cap, a real Pi / real pump.
  - Tools: `backend/tools/refill_test.py`, `check_refill.py`, `check_p2.py`.
  Earlier, 2026-12-01: VM alpha container `rayye-alpha` (127.0.0.1:8001) ran `rayye-api:0.4.0-alpha.4`
  (same volume `rayye-alpha-data` + token; `RAYYE_FIREBASE_PROJECT_ID=rayye-4de2f`; UID allowlist from `~/rayye-alpha.uids`);
  `/health` OK. Rollback: image `rayye-api:0.4.0-alpha.2` is still on the VM; build source left in `~/rayye-build-alpha4` on the VM.
  The cloud `duration_s` cap is 600 s (= Pi `max_run_s`), in the repo since 23045b4.
  Production (`rayye-api`) still runs 0.3.2 – checksum matches the repo.
- **Edge (Pi `rayyeport`):** heartbeat works end to end Pi → SSH tunnel → alpha:
  health check + `POST /devices/{id}/heartbeat`, `last_seen` recorded.
  One-shot HTTP retry added for the uvicorn keep-alive race.
- **Edge decision-maker:** `edge/edge/main.py` (2026-11-30, PR #3; PROTO=2 on 2026-12-01) – runs in
  SIMULATION_MODE only. Requires PROTO=2 (firmware 0.3.0) and refuses older Megas.
  Follows the confirmed hydraulic layout (HARDWARE.md): source SV1 (water) or SV2 (fert) + zone SV3/SV4
  + MV1 open → P1 (since 2026-12-18 P1 waits 3 s after the valves, see below); Pi-ended run: P1 + P2 off → 1 s → valves off → MV1 closed. Lockout/shutdown use
  ALLOFF (Mega safe order); while STOPPING=1 the Pi sends no SETs, `NAK BUSY` = wait, not an error.
  Hard interlocks in `interlocks.py`
  (never SV1+SV2; P1 only with exactly one source, MV1 open, ≥1 zone valve), checked before every
  SET and on every Mega STATUS (breach → P1 off + lockout). Zone moisture = mean of its 2 sensors.
  Stops on tank empty, rain, missing sensors, link down; **lockout** (manual reset) on interlock
  breach, no flow, Mega MAXON, MV1 failure, 3 Mega reboots/link losses in 10 min. Hooks for
  the open rules: `tank_empty()`, `select_source()`, `refill_wanted()` (P2 auto refill since 2026-12-02, see below).
  `python -m tests.check_main` 51/51 pass (2026-12-18) (virtual time; every run also checks that no valve closed
  with a pump on or < 1 s after a pump stop); live runs pass against the Python sim and the firmware
  0.3.0 `mega_sim` (normal + Pi stall); a 0.2.0 build is refused. Not yet: run on the Pi, real sensors (ESP32), real MV1.
- **Edge: valves open 3 s before P1 (2026-12-18, decided by Mostafa; NOT committed, offline tests only, not yet on the Pi):**
  - `Settings.p1_lead_s = 3.0` (controller clock, so `--speed` and the virtual-time tests behave the same). P1 turns on no earlier
    than 3 s after the LAST source/zone valve ON command was accepted by the Mega AND not before MV1 is confirmed open (whichever is
    later). The check sits in `_pump_allowed()`, evaluated right before `SET P1 1` together with the hard interlocks. Applies to every
    P1 start: automatic runs, `water_zone`, and the restore after a Mega reboot / watchdog trip (valves re-sent -> P1 3 s later).
  - Stop during the lead (stop_all, lockout, tank empty, rain, link down, and now also wet / soil sensors missing for an automatic run)
    acts at once: P1 never starts, valves close in the usual order, MV1 closes, no extra lockout. The "water path did not open in time"
    lockout now fires after 30 + 5 + 3 s. No-flow check still counts from P1 ON; max run time and `water_zone` duration count from
    P1 ON (the zone keeps its full pumping time; valves are open 3 s longer, far below the Mega's 30 min cap).
  - P2 (refill, refill_tank, set_actuator P2) unchanged. Status line shows `opening Zx` for the ~3 s lead; event
    "P1 ON from the ... tank (moisture ..%, 3.0 s after the valves)". No firmware / backend / app change.
  - check_main 51/51 (6 new), check_cloud 31/31, check_ble 18/18, check_service 8/8 (2026-12-18). Bench test on the Pi still to do.
- **Edge pre-bring-up gaps closed (2026-12-06, committed, offline tests only):**
  - `edge/requirements.txt` now has `pyserial==3.5` and `tinytuya==1.21.2`; deploy README step 2 is plain
    `pip install -r requirements.txt`.
  - **Real MV1 driver** `TuyaMV1Valve` in `edge/edge/mv1_tuya.py` (tinytuya `OutletDevice`, switch data point `1`, True = open),
    same interface as the simulated `MV1Valve`, which stays the default. Select with `--mv1 tuya` / `RAYYE_MV1=tuya`
    (`Settings.mv1_driver`). Id + local key read at run time from the tinytuya wizard `devices.json` on the Pi
    (`--tuya-devices` / `RAYYE_TUYA_DEVICES`, default `~/rayye/devices.json`; `--mv1-name` / `RAYYE_MV1_NAME` if it lists
    several; `RAYYE_MV1_IP`, `RAYYE_MV1_DPS`); never in the repo, logs, errors, events or the status line (redacted;
    tinytuya's own logger capped at WARNING). State starts `unknown` (closed while idle); every move is confirmed by
    reading the data point back, command re-sent every 5 s; no confirmation within 15 s / Tuya error / exception ->
    state `unknown` + `MV1Error` -> the existing MV1 failure lockout. Bad/missing devices.json -> exit 2 (not retried).
    Unit `TimeoutStopSec` 45 -> 60 s (room for a Tuya move + the closing move). Tested only with a fake tinytuya.
  - **MV1 fallback (relay ball valve on the Mega): needs a firmware change**, not made. PROTO=2 has no spare output
    (SV1-SV4, P1, P2 use all 6 relays; `MASTER` cannot be SET; an unknown name gets `NAK BADOUT`). Needed: a new `MV1`
    output (pin + relay, e.g. D29 on a spare 1-ch relay; 2 outputs if the valve is 3-wire open/close), in VERSION `OUTPUTS=`,
    STATUS and the valve stage of the safe shutdown (closes with the valves, 1 s after the pumps), max-ON cap for a
    powered-open valve, then PROTO=3 and the edge driver behind the same MV1 interface.
  - Refill checks: the 25 % auto trigger (`t_auto_refill`) and `stop_all` during a refill (manual: `t_manual_refill_no_overlap`,
    automatic: `t_stop_all_holds_auto_refill`) were already covered; `t_refill_cap` now also proves the 600 s rest ends with
    a new refill (P2 on, 300 s, off, 600 s, on again).
  - Status line after a normal shutdown prints `STOPPED` instead of `LINK DOWN`.
  - check_main 45/45, check_cloud 25/25, check_ble 18/18, check_service 6/6 (2026-12-06).
- **Edge cloud config + device token (2026-12-06, committed, offline tests only; not yet run against alpha.6 or on the Pi):**
  - `ConfigPoller` in `edge/edge/cloud.py` (+ `APIClient.get_config`): `GET /devices/{id}/config` at start, then every 60 s
    on its own thread. Acts only when `version` changes. Per zone `low` -> start an AUTOMATIC run below it (was the global
    `dry_pct`), `high` -> stop the automatic run at/above it (was `wet_pct`); `null` = built-in 30 / 45. Changes nothing else:
    commanded runs, max run time, soak, tank, rain, no-flow, interlocks, lockouts untouched.
  - Validation: numbers only (no bool / string / NaN), 0-100, high >= low + 5 (after filling nulls), int zone ids, no
    duplicates, version present. Any bad value rejects the whole config; the last good one stays (event + log once per
    bad version). Zones the Pi does not have are ignored. Last good config in the edge SQLite (`settings.cloud_config`),
    loaded at start (re-validated) -> a restart without cloud keeps it; cloud down / no config ever -> built-in values,
    watering never blocked. Startup line prints the active thresholds.
  - `edge.service`: token from `~/rayye/.device_token` if it exists, else `~/rayye/.alpha_token` (only the file NAME is
    printed). `RAYYE_CLOUD=production` only with `.device_token` + `RAYYE_PROD_URL` (https); otherwise exit 2. Default
    (`RAYYE_CLOUD=off`) unchanged. Deploy README: `.device_token` (chmod 600) + production step 13. One `.device_token`
    per cloud (alpha and production tokens differ).
  - check_main 45/45, check_cloud 31/31, check_ble 18/18, check_service 8/8 (2026-12-06). Not yet run against alpha.6
    or on the Pi.
- **Lockouts persist (2026-12-02):** edge.main clears a stored lockout at start only for a simulated run
  (SIMULATION_MODE=true and no `--port`); with a real Mega or SIMULATION_MODE=false it survives crash-restarts /
  reboots until the cloud `reset_lockout` or `--reset-lockout` (journal: `LOCKED OUT (kept from an earlier run)`).
  Tests in check_main. -> `rayye-edge.service` may be enabled for boot once the Pi bench steps pass.
- **P2 auto refill ON by default (2026-12-02, placeholder numbers, `edge/edge/tank_rules.py`):** water tank <= 25 % ->
  P2 until 90 %, hard cap 300 s per refill (the well has no level sensor) then 600 s rest; stops on a missing level.
  No overlap with a zone run (`allow_during_zone_run`, default false): a refill never starts during a run, automatic
  runs wait for the refill (else a run starting at 16 % would cut it short and drain the tank again), a cloud
  `water_zone` stops it. Change with `--no-refill`, `Settings.refill`, or the `refill` block of `data/ble_nodes.json`.
  **15/25 % hysteresis note:** with BLE tanks P1 may not use a tank below 15 % until it is above 25 % again; the refill
  starts at 25 %, so it lifts an empty tank back into the usable range. (Simulated tanks keep the plain < 15 % rule.)
- **refill_tank command (2026-12-02, backend + app + edge):** backend 0.4.0-alpha.5 (deployed to
  alpha 2026-12-02) adds `refill_tank` {duration_s 1-300; 422 above 300; 409 while P2 disabled}, same queue/ACK/TTL 120 s as
  water_zone. 79/79 tests. App: tap the dashboard tank -> tank screen (30 s-5 min picker, "Refill tank"); ACK done =
  "Refilling…" (P2 started, not finished) until P2 reported off / time up / stop_all; rejected/failed/expired = warning.
  Simulated service refills too. flutter test 46/46.
  Edge (`Controller._cmd_refill_tank`): starts B's `RefillLogic` by hand, so the automatic stop rules apply unchanged
  (90 % full, missing level, zone run, lockout, 300 s cap + 600 s rest) plus the commanded duration_s; ACK done = P2 started.
  Rejected: > 300 s, tank already >= 90 %, no level, `--no-refill`, lockout, link down / Mega stopping / P2 latched,
  zone run in progress, P2 on via set_actuator, resting after the cap. Already refilling -> done ("already running").
  Automatic runs wait for it; a cloud water_zone or stop_all stops it. `stop_all` also stops an AUTOMATIC refill and
  holds the automatic refill off for cooldown_s (600 s); a refill_tank command is still accepted during that hold
  (decided 2026-12-02). check_main 41/41, check_cloud 25/25,
  check_ble 18/18, check_service 6/6 (all re-run in main 2026-12-02/03). alpha -> laptop edge refill verified (script) and from the app on a real phone ("Refilling…" shown, 2026-12-02).
- **Edge BLE reader (2026-12-01/02):** opt-in `python -m edge.main --sensors ble [--ble soil,tanks|soil|tanks]
  [--ble-config F] [--ble-adapter hci0]`; default stays `--sensors sim` (today's commands unchanged). Raw node values ->
  % with the calibration in `edge/edge/ble_config.py`, overridable by `data/ble_nodes.json` (see
  `edge/edge/ble_nodes.example.json`). A reading counts only while its last VALID value is < 60 s old; a repeated advert
  sequence number is not a new reading (the radio keeps advertising if a node's loop hangs). Tank rule (placeholder):
  empty < 15 %, stays empty until > 25 %, no valid reading 60 s (or none since start) = empty -> blocks / stops P1.
  bleak==3.1.0 in requirements.txt. `python -m tests.check_ble` 18/18 (incl. a g++ host build of the firmware's
  payload builder). Not yet run against real nodes or with bleak on the Pi.
- **Edge systemd unit (2026-12-02, `edge/deploy/`):** `rayye-edge.service` runs `python -m edge.service` (launcher:
  settings from `~/rayye/edge.service.env` – RAYYE_PORT (/dev/ttyACM0, by-id path or `sim`), RAYYE_CLOUD off|alpha
  (token from `.device_token`, else `.alpha_token`; production only with `.device_token` + https `RAYYE_PROD_URL`),
  RAYYE_ARGS e.g. `--sensors ble`; forces SIMULATION_MODE=true;
  status line every 60 s). SIGTERM -> safe shutdown; Restart=on-failure (10 s, max 5 in 10 min); exit 2 = config error,
  not retried. `rayye-alpha-tunnel.service` replaces the tmux tunnel. Install guide `edge/deploy/README.md`.
  `python -m tests.check_service` 6/6; SIGTERM path checked on Linux (WSL), `systemd-analyze verify` clean.
  NOT yet installed on the Pi. MV1 simulated by default (`RAYYE_MV1=tuya` for the real valve, not yet tested on it)
  -> bench / soak runs only.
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
  `stop_all` on a commanded run. `python -m tests.check_cloud` 31/31 pass (fake API client; incl. the config poller).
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
  after `EVT WATCHDOG ALLOFF`, valves + master +1042 ms, `TRIPS=1`.
- **ESP32 OTA updates, fw 0.3.0 (2026-12-22, firmware chat, uncommitted; COMPILED ONLY, NOT TESTED ON HARDWARE - nothing flashed):** both roles. After each boot Wi-Fi is on
  for 45 s (`OTA_WINDOW_MS`) with ArduinoOTA as `rayye-esp32-<N>`, then BLE-only; OTA runs in its own lower-priority task so sampling and adverts continue. BLE format and payloads unchanged.
  Credentials in gitignored `rayye_node/secrets.h` (template `secrets.example.h`; missing = build error). Upload helper `firmware/esp32/tools/ota_upload.py`. Steps: HARDWARE.md "Firmware build and OTA update".
  - **Size (arduino-cli 1.6.0, core 4.0.0, `PartitionScheme=min_spiffs`):** SOIL 1,757,308 B, TANKS 1,751,932 B of a 1,966,080 B slot (89 %); does not fit the default 1,310,720 B. **First flash of each board by USB with min_spiffs.**
  - **Tests:** helper against a fake node on localhost only (upload, wrong password, wrong-node image). check_main 51/51, check_cloud 31/31, check_service 8/8. **check_ble stops at test 3 (exit 1):** it pins
    `FW_VERSION "0.2.0"` (`edge/tests/check_ble.py`, outside this chat's files); with that string changed to 0.3.0 in memory: 20/20 (g++ host build of `buildPayload` still skipped, no g++).
  - **NOT verified:** the longest advert gap in the window (target < 15 s; by design about 2 s; the node prints the measured value when the window closes), free heap with Wi-Fi + BLE, any real upload.
- **ESP32 4-sensor soil node (2026-12-21, edge/firmware chat, uncommitted, OFFLINE-TESTED ONLY - nothing flashed, no packet received):**
  fw **0.2.0**. Final layout (Mostafa): **esp32-1 = all 4 soil sensors** GPIO 32 = SM1A, 33 = SM1B (zone 1), 34 = SM2A, 35 = SM2B (zone 2), ADC_11db each,
  same 16-sample average and 50-4050 valid range, 3V3 sensor supply; **esp32-3 = tanks, unchanged** (format 1, same pins, same packets); **esp32-2 retired**
  (the sketch refuses `-DRAYYE_NODE=2`, it is no longer a default node on the Pi, its adverts are ignored as an unknown node). The role now follows the node number
  (1 = soil, 3 = tanks), so the build flag is just `-DRAYYE_NODE=1|3`. Soil advert = **format 2**: 15-byte payload (uint32 seq + 4 x uint16, 0xFFFF per bad sensor);
  whole advert 3 + 19 + 9 = **31 bytes exactly** (static_assert in the sketch + `check_ble`; name kept). Pi: `ble_protocol` decodes formats 1 and 2 and rejects unknown
  formats / wrong lengths; `ble_config` default nodes `esp32-1` soil (SM1A, SM1B, SM2A, SM2B) + `esp32-3` tanks, `validate()` wants 4 channels for soil, 2 for tanks,
  and no channel on two nodes; `NodeCache` drops a packet whose channel count does not match the node (e.g. a soil board still on 0.1.0). Freshness stays per sensor
  (60 s); zone value = mean of the zone's own sensors that report (edge/main.py unchanged); a silent soil board now stops BOTH zones' soil (safe: "not reporting").
  Calibration: one entry per sensor in `data/ble_nodes.json` (placeholders dry 2900 / wet 1300). **Tests:** check_ble 20/20 (new: 4-channel round trip, one invalid of four,
  old format-1 tanks packet, esp32-2 ignored, unknown format rejected, 4-channel config validation, 31-byte size, one-sensor-invalid run), check_main 51/51,
  check_cloud 31/31, check_service 8/8. The g++ host build of `buildPayload` was **skipped** (no host g++ on the laptop). **arduino-cli 1.6.0, core 4.0.0:** SOIL
  (`-DRAYYE_NODE=1`) 1,094,541 B (83 %), TANKS (`-DRAYYE_NODE=3`) 1,089,345 B (83 %), no sketch warnings; `-DRAYYE_NODE=2` fails with the "retired" error.
  Open: cloud soil records still carry `node_id` `esp32-<zone>` (zone 2 rows say `esp32-2`; edge/main.py `_queue_cloud_records`, a label only, kept so the cloud history keys do not change).
- **ESP32 nodes (2026-12-01/02; superseded by the 2026-12-21 entry above for the soil board):** sketch `firmware/esp32/rayye_node` (fw 0.1.0), one sketch for all boards: build flags
  `RAYYE_ROLE=ROLE_SOIL|ROLE_TANKS`, `RAYYE_NODE=1..3` (esp32-1 Zone 1, esp32-2 Zone 2, esp32-3 tanks; ESP-4 spare = flash
  as the node it replaces). Broadcast-only BLE advert every 2 s (company id 0xFFFF): format, role, node, uint32 seq,
  2 raw channels (soil ADC / tank distance mm, 0xFFFF = invalid). Calibration stays on the Pi. **Compiles with arduino-cli
  on esp32 core 4.0.0** (data dir `D:\arduino15`; ported to the core 4.0 BLE API, needs core >= 4.0): SOIL 1,094,397 B /
  TANKS 1,089,257 B flash (83 %), no sketch warnings. (The GPIO 36 / 33 per-board soil pins are superseded by the 2026-12-21 4-sensor node.) The Rayye sketch itself is still not flashed. Build: `arduino-cli compile --fqbn esp32:esp32:esp32
  --build-property "compiler.cpp.extra_flags=-DRAYYE_ROLE=ROLE_SOIL -DRAYYE_NODE=1" firmware/esp32/rayye_node`.
  **ESP32 / BLE bench tests 2026-12-17..21 (hardware chat; sketches in `firmware/esp32/ble_test`, `ultrasonic_test`, `soil_test`, `soil_ble_test`, test node 9):**
  - **Seen:** a BLE test sketch compiled with arduino-cli (core 4.0.0) and flashed to a board on COM4; its serial output showed `sent seq=0..6` (screenshot). `soil_ble_test` compiled (1,094,521 B, 83 %); the outcome of its upload was not reported.
  - **Reported by Mostafa, no numbers seen:** the water ultrasonic sensor works with VCC on VIN (5 V); it gave invalid readings on 3.3 V with a 135 cm ethernet cable. The sensors need 5 V, and the 10k/20k ECHO divider is only right at 5 V.
  - **NOT verified:** the Pi has not received any BLE packet yet. Its first scan failed with `BleakBluetoothNotAvailableError` (no Bluetooth adapter found by bleak); the fix (`rfkill unblock bluetooth`, `systemctl start bluetooth`, `bluetoothctl power on`) was given but no result was reported. Also not verified: the real `rayye_node` sketch on a board, soil raw values and the soil sensor model (3.3 V behaviour), the fert ultrasonic sensor, two boards at once, calibration, range, any run of `--sensors ble`.
  - The Arduino IDE's own ESP32 package has no `BLE.h`; build BLE sketches with arduino-cli (core 4.0.0, data dir `D:\arduino15`).
- **App (2026-12-02):** Flutter, `ApiIrrigationService` (Firebase ID token on every request) selected with
  `--dart-define=RAYYE_BACKEND=api`, `RAYYE_API_BASE_URL`, `RAYYE_DEVICE_ID`; default stays the simulated service.
  **Verified on a real Android phone** against alpha through the laptop tunnel (`adb reverse tcp:8001 tcp:8001`): login session
  persists, dashboard shows Online with live zones and tank, the Refill button on the tank screen works ("Refilling…").
  **App work 2026-12-06 (demo push; committed 2026-12-06; tried on a real phone against alpha.6 the same evening and reported OK by Mostafa, no per-step figures recorded):**
  - Login fix applied: `firebase_auth` `^4.20.0` (resolved 4.20.0 with `firebase_auth_platform_interface` 7.3.0, `firebase_core`
    2.32.0 unchanged; `pubspec.lock` changed too). Fresh login reported OK on the phone 2026-12-06. The three TEMP debug lines in
    `app/lib/services/auth/firebase_auth_provider.dart` were still in the working copy on 2026-12-10 although a commit message said they were removed;
    removed from the file 2026-12-10 (`catch (e, s)` -> `catch (_)`), still to be checked with `flutter analyze` / `flutter test` and committed by Mostafa.
  - Tank screen: **Stop refill** button while "Refilling…" -> `stop_all` (no refill-only stop exists), shows Stopping… / success / warning.
  - **Manual control** screen (dashboard -> "Manual control"): timed `set_actuator` for SV1-SV4 and P2 (15 s-5 min), ACK shown per row
    (Running… / Rejected / Failed / Expired), **Stop all** = `stop_all` (no per-zone stop in ARCHITECTURE.md, none invented). P1 / MV1 not offered.
  - "Watering…" re-check: after a `stop_all` ACKed `done`, a stale "on" report (older than the ACK, for 60 s) no longer revives
    "Watering…" / "Refilling…". A rejected stop leaves them on.
  - **Alerts:** list already worked; Clear now also calls `POST /notifications/read-all {up_to_id}` and the list hides `read_at` rows.
    **Thresholds:** zone detail -> "Edit thresholds" -> low/high sliders -> `GET/PUT /zones/{id}/thresholds`. Both endpoints are
    **backend alpha.6 (deployed to alpha 2026-12-06)**: on alpha.5 they return 404 and the app shows the error / a warning. They store
    config only; the edge does not read it yet.
  - `flutter test` 95/95; `flutter analyze` 0 errors/warnings, 9 existing deprecation infos (`withOpacity`, `EquatableMixin`) in untouched code.
  - **App 2026-12-11 (committed and pushed per `git status` 2026-12-12, offline tests only, not tried on a phone or against a server):** read-only **Advice** card on the zone
    screen (`app/lib/widgets/advice_card.dart`, model `app/lib/models/zone_advice.dart`, `IrrigationService.loadAdvice` ->
    `GET /zones/{id}/recommendation`, backend alpha.7, **not deployed**; a 404 / offline / timeout shows "Advice unavailable"). No apply
    button, sends only that GET; link "Review thresholds - you decide" opens the Thresholds screen. Shows status + current mean, effective
    thresholds, recommended (volumetric; "not convertible to sensor % until calibrated"), forecast, fertigation ("schedule-based, no
    fertigation sensor"), placeholder-margin flag, expandable "Why" (data used + source rows). No agronomic numbers in app code. Loads on open,
    on the card's refresh button, and on the zone screen's data refresh at most once per 60 s. `flutter test` 114/114 (19 new in
    `app/test/advice_test.dart`); `flutter analyze`: no new issues, same 9 known infos.
  - **App 2026-12-18 (manual control, uncommitted, offline tests only, not tried on a phone):** presets now 5 s, 10 s, 30 s, 1 min, 5 min (none dropped: cloud and Pi both accept `set_actuator`
    `duration_s` 1-600), plus a custom field in whole **seconds** (1-600, messages for empty / too small / too large / not a number; a preset and the field are never both active).
    Each SV1-SV4 / P2 tile shows **Stop** and the time left while the Pi reports it on (`GET /actuators`; a 60 s stale-"on" rule after a stop, like `stop_all`). `set_actuator` has an off form
    (`on:false`, no duration): Stop uses it only for a run this app session started (time left known); for a run started elsewhere (other phone, refill, zone run, app restarted) the time left is
    unknown and the button reads **"Stop all"** and sends `stop_all`, because the Pi's `set_actuator` off does not end a refill's P2 or a zone run's valve (it ACKs done for P2, rejects the valve).
    P1 / MV1 still not offered or sent. `flutter test` 135/135 (21 new); `flutter analyze` no new issues, same 9 infos.
- **Safety fix (2026-12-02):** the no-flow (dry-pump) check is ON by default whenever a real Mega is used (`--port`);
  `--bench` turns it off for dry bench runs only (remove before water goes in). Legacy `safety.py` removed.
- **CI (2026-12-02):** GitHub Actions `tests.yml` - backend pytest (`pytest tests`, Python 3.12 and 3.14.3), edge checks,
  Flutter analyze + test (3.41.5). Result of the latest run to be confirmed on the Actions tab.
- **Docs:** `docs/WALKTHROUGH.md` (viva walkthrough: architecture, command path, interlocks, lockouts, refill, Mega
  shutdown/watchdog, BLE path, Q&A) matches main as of 2026-12-02.
- **Repo:** restructured into `app/ backend/ edge/ firmware/ docs/` (2026-11-30).

## Next tasks (2026-12-12; the critical path is hardware; the Pi, the Mega link and the cloud link are up)
Done earlier (see sections above): edge code in `edge/`, decision-maker, v0.4 backend + alpha.6, edge cloud client, Mega bench test, BLE reader,
systemd unit written, app screens, MV1 driver (fake-tested), cloud thresholds (offline).
1. **Pi bring-up: mostly done 2026-12-12** (see "Pi bring-up 2026-12-12"). Left: place the Pi's own `.device_token` (RUNBOOK B6-8; the shared `.alpha_token` is in use) and clear the alpha token
   from the Pi's shell history; repeat the SIGKILL test with a relay ON and confirm it drops within ~3 s; enable at boot (step 12) only after the dry soak, and never with `--bench` once water is in.
2. **ESP32:** first get the Pi's Bluetooth working and see one node's packet in a short bleak scan (open, see "ESP32 / BLE bench tests"); then run the Rayye sketch on a board (serial, BLE scan, then `--sensors ble`); flash and wire the other nodes per HARDWARE.md; calibrate soil and tanks.
3. **Relay hardware (with the teammates):** coils click (reported 2026-12-12, Mega 5 V as the coil supply, no loads). Left: confirm the channel for each output (SV1-SV4, P2, and P1 via a zone run),
   the separate 5 V coil supply (JD-VCC jumper off, coil supply GND not tied to the Mega GND) and the 30-min dry soak with `--bench`; decide the **master relay and an E-stop or hand switch before any water**;
   wire the loads one output at a time. Remove `--bench` before any water goes in.
4. **MV1:** `tinytuya scan` / wizard on the Pi, hand test with `--mv1 tuya`; fallback decision (relay ball valve needs Mega firmware + PROTO=3).
5. **Flow meter** bucket test; first real watering and refill from the phone; re-verify on real hardware: `stop_all` during a refill, the automatic 25 % trigger, the 300 s cap.
6. **Cloud thresholds end to end:** the Pi applied low 30 / high 55 from alpha on 2026-12-12 (stop point seen at 55 %). Still to do: change a threshold on the phone and expect "Cloud config ... accepted" within 60 s.
7. **Safety tests:** Pi silent -> Mega all OFF; low reservoir; stale sensor.
8. **Install** on the bed (or bench rig), then a 48-72 h soak.
9. **Production:** RUNBOOK section C, register `rayyeport`, per-device tokens, edge production path (`.device_token` + `RAYYE_PROD_URL`).
10. **App without the 8001 tunnel (live demo setup) - DONE 2026-12-21 (see Go-live 2026-12-21; login from scratch and a real relay run still untested):** deploy alpha.7 to alpha, then production (RUNBOOK section C with the alpha.7 image), register `rayyeport`, issue its token, set the Pi to
    `RAYYE_CLOUD=production` with `RAYYE_PROD_URL`, and build the app with `flutter build apk --dart-define=RAYYE_BACKEND=api` (default URL is the production https one; `RAYYE_BACKEND` defaults to `sim`).
    Until then the phone needs the laptop tunnel and `adb reverse tcp:8001 tcp:8001` (adb: `D:\AndroidSDK\platform-tools\adb.exe`), and `adb reverse` is lost whenever the USB link blinks.
11. **Docs and checks:** ~~fix the quoting of `RAYYE_ARGS`~~ (done in the repo 2026-12-18; copy `edge/deploy` to the Pi with the next update); update `docs/WALKTHROUGH.md` (manual control, thresholds, per-device tokens, Tuya driver), write the demo script, confirm CI is green on the Actions tab, housekeeping (old worktrees, private repo, Supabase).

## Waiting on Mostafa
- Active-LOW/HIGH result for the **1-ch** master relay (`MASTER_ACTIVE_LOW`, assumed true). 6-ch confirmed active-LOW.
- Confirm **P2** = submersible pump in the simulated well, refilling the water tank (assumption), and the
  placeholder refill numbers: stop at 90 %, 300 s cap (+ 600 s rest), no overlap with a zone run (start at <= 25 % and
  the tank thresholds 15 % / 25 % / 60 s are decided – DECISIONS.md 2026-12-02).
- Manual refill command `refill_tank` (app -> cloud -> Pi): backend + app + edge done, alpha.5 deployed,
  alpha -> edge verified; tried from the app on a real phone 2026-12-02 and 2026-12-06 (Refill and Stop refill, reported OK).
- **Fertigation trigger** (when to use SV2 instead of SV1). For now manual (`--source fert`) or by
  hour (`--source schedule --fert-hours 6,18`); hook `select_source()`.
- **Further interlocks** beyond the 4 hard ones in HARDWARE.md (e.g. P2 vs water-tank level).
- Flow meter YF-S201C: bucket-test calibration of pulses per litre (450 used until then).
- Valve and pump voltages/currents (relay contact rating, supply sizing).
- Mega pin for SV1–SV4, pump 1–2, flow meter: wired 2026-12-12 as reported, per the HARDWARE.md table (D22-D27, master D28, flow D2); confirm they match line by line. MV1 is not on the Mega.
- **E-stop / hand switch:** no master relay (decided 2026-12-22); decide how the actuator supply can be cut by hand before any water.
- MV1: paired in the Tuya app. Real tinytuya driver written 2026-12-06 (fake-tested only): on the Pi run the
  tinytuya wizard / `tinytuya scan` (devices.json stays on the Pi), then a hand test with `--mv1 tuya` (check data point 1
  opens/closes the valve and how long it takes; adjust `RAYYE_MV1_DPS` if not). Decide if a relay ball valve fallback is
  wanted (needs Mega firmware + PROTO=3, see Edge section).
- **Delivery date** (20 Dec assumed): ask the funder for a firm date; they attend the delivery.
- **Cloud threshold behaviour mid-run:** a changed threshold applies at once, also to an automatic run in progress; only the 600 s max run time caps a run if `high` is
  set very high. Confirm this is wanted before the first real watering.
- Soil sensor model (2 per zone, all 4 on ONE ESP32 esp32-1 since 2026-12-21) and calibration: dry/wet raw ADC per sensor
  (SM1A–SM2B) and empty/full distance (mm) per tank – put them in `data/ble_nodes.json` on the Pi
  (placeholders: dry 2900 / wet 1300, empty 600 / full 250 mm).
- Ultrasonic tank sensor model (JSN-SR04T-style assumed: 5 V, ~200 mm blind zone, 3.3 V trigger OK?).

## Known issues / cautions
- Flutter Android build needs Java in each PowerShell window: `$env:JAVA_HOME="D:\Android Studio\jbr"` and add `%JAVA_HOME%\bin` to `Path` (flutter doctor does not see a JDK;
  optional `flutter config --jdk-dir="D:\Android Studio\jbr"`). Also `GRADLE_OPTS=-Djava.io.tmpdir=C:\gtmp`.
- The dashboard shows Offline until an edge heartbeats as `rayyeport`: the SSH tunnel, the edge and `adb reverse` are three separate things to start. 2026-12-12: the Pi is now the edge (its own tunnel service); the phone still needs the laptop tunnel and `adb reverse`, and must not run a second edge as `rayyeport`.
- Pi had a brown-out reboot on 2026-11-29 – check the power supply.
- Bench 2026-12-01: the Mega's USB serial **locked up once** (USB still enumerated, no replies, bootloader no sync;
  fixed by replugging USB) right after 4 relays were on. Also one truncated `STATUS` reply and one unanswered
  `PING` (edge retry recovered) in ~6 min. Suspect relay coil current on the Mega/USB 5 V – power the relay coils
  from a separate 5 V supply (JD-VCC jumper off, coil supply GND to JD-VCC GND only – not tied to Mega GND, so the optocouplers keep them isolated) and recheck. The first upload after plugging in
  also timed out once (second try OK).
- Pi shell history may still contain the alpha token – clear it.
- 2026-12-12: the Mega's USB link to the Pi dropped once (`-71` errors, then silent); cause unknown. `RAYYE_ARGS` with spaces must be in double quotes (README/env example fixed 2026-12-18).
- 2026-12-12: with simulated sensors the Pi uploads fake readings to alpha; ignore them (or clear them) before judging real data or the Advice card.
- `rayyeport` was registered on production on 2026-12-21 (see Go-live 2026-12-21). RUNBOOK C7 still says the edge refuses production: out of date, the `.device_token` + `RAYYE_PROD_URL` path works (heartbeat ONLINE).
- Pi `.env` points at production; alpha runs use command-line overrides only (the systemd launcher refuses
  `RAYYE_CLOUD=production` unless `.device_token` + `RAYYE_PROD_URL` are set, and never sends the shared token there).
