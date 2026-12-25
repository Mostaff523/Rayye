# Rayye – session reports, 25 Dec 2026

## 1. App – a Fertigate button for each zone (25 Dec)

Pasted 2026-12-25 11:58. Records-chat notes: the tank-age change and the 24 Dec records were committed at 23:30 and 23:36 on 24 Dec. DECISIONS.md carries uncommitted rows from 24-25 Dec written by the planning chat, including "Decided (Mostafa): a fertigation button for each zone (SV2 instead of SV1), built before delivery". The Pi (`--source fert`) and backend (`source: water | fert`) already accept the command (checked in the code). STATUS notes, from reading edge/main.py, that a commanded fert run ignores soil moisture and that the Pi writes no water/fertigation entry to the cloud's run history.

```text
Session name and date: App session: a fertigation button for each zone, 2026-12-25
Goal: Let each zone start a fertigation run from the app, clearly separate from watering.
Outcome: done (in the app and simulator; not tried on a phone or the Pi)
Files changed:
  app/lib/screens/dashboard_screen.dart - Fertigate button on the zone card; purple while fertigating; long rejection text wraps
  app/lib/screens/zone_detail_screen.dart - Fertigate button; "Fertigating…" state
  app/lib/services/irrigation/irrigation_service.dart - fertigateZone, zoneFertigating, zoneCommandPending, zoneRunSeconds
  app/lib/services/irrigation/api_irrigation_service.dart - sends source fert; fertigating label and rejection messages
  app/lib/services/irrigation/simulated_irrigation_service.dart - simulated fert run, stop and rejection
  app/lib/theme/app_theme.dart - fertigation colour
  app/lib/widgets/pump_button.dart - fertigation colour and icon while running
  docs/STATUS.md - entry at the top of "Where things stand"
Files added:
  app/lib/widgets/fertigate_button.dart - button and confirmation dialog
  app/test/fertigation_test.dart - tests for both buttons' source, rejection, state and simulator
Files deleted or moved: none
Where the work is: main folder, branch main, not committed. docs/DECISIONS.md was already modified before this session and not edited by it.
Tests: flutter test 182/182; flutter analyze 9 infos (deprecations), no errors or warnings
Verified on real hardware or live server: none
Not verified: layout and confirmation on the phone; a real rejection from the Pi; SV2 (not SV1) switching on a real fert run; which tank-sensor mode the Pi service uses
Issues: a compile error (const in the simulator) fixed; one full test run went past 10 minutes and was stopped (cause not confirmed; the later full run passed normally); the existing "Rayye Garden" header row overflows by 61 px at 400 px width in tests - test screen widened to 600 px; open: check the header on the phone
Decisions (all default): fixed 60 s for both, because watering has no duration picker today; button on both the dashboard card and the zone screen; a fert run doesn't update "Last watered"; a running zone is named water or fertigation from the SV1/SV2 state the Pi reports; the simulator refuses a fert run when the tank is below 15 % or another run is active
New connections: the app now sends water_zone with source "fert" (an existing command), and reads the SV1/SV2 states from /actuators. No new endpoints.
Docs updated: STATUS only
Suggested commit message: App: add a Fertigate button per zone (confirmation, fertigating state, simulator, tests)
Next step: build the APK with RAYYE_BACKEND=api and try the button on the phone, then one run with the Pi to see SV2 switch.
```

## 2. Edge – actuator behaviour simulation (25 Dec, midday)

Pasted 2026-12-25 12:13. Records-chat notes: no commits since 24 Dec 23:36. STATUS.md lists the "five other surprises": a manual valve stays open past its time while P2 runs; "P2 off" is answered done during a refill but P2 keeps running; P2 switched on by hand ignores the 90 % stop; a commanded run starts in a zone with no soil reading; after any Stop automatic refill waits 10 min. Refill start: code default and example config 25 %; 20 % must be set as refill.start_at_pct in the Pi's data/ble_nodes.json.

```text
Session name and date: Edge: actuator behaviour simulation, 2026-12-25
Goal: Simulate valve and pump behaviour of the current setup before the hardware test
Outcome: done (the simulation works; its stop_all check fails because of real controller behaviour, reported and not fixed)
Files changed:
  docs/STATUS.md - one new entry
  edge/README.md - how to run the simulation
Files added:
  edge/edge/behaviour_sim.py - the simulation
  edge/tests/check_behaviour.py - tests that its checks catch a broken controller
Files deleted or moved: none in the project
Where the work is: main folder, branch main, not committed
Tests:
  check_behaviour 10/10, check_main 53/53, check_ble 20/20, check_service 8/8, check_soil_sleep 25/25
  Simulation, 300 runs of 30 min (seeds 2512-2811) and 100 runs (seeds 42-141): 5 of 6 checks pass, stop_all fails
  Same 300 seeds with refill start 25 %: same result, without the 20-25 % gap
Verified on real hardware or live server: none
Not verified: all 8 table actions on the hardware; the Pi's actual ble_nodes.json, RAYYE_ARGS and code version; the config command tried only on a laptop copy; Mega reboots and USB drops are not in this simulation
Issues:
  Stop restarts watering in a dry zone: open
  20-25 % tank gap with refill start 20 %: open
  The five other surprises: open
  P2 did not start in the first version of the table because Stop came before it: solved by reordering
Decisions:
  Refill start 20 % and thresholds 30 / 55 % in the simulation (Mostafa)
  Tank calibration 300 / 60 mm (23 Dec decision; STATUS also mentions 325 / 80 on the Pi) (default)
  100 runs of 30 min by default (default)
  stop_all check left failing rather than loosened (default)
  Extra check for the 3 s P1 delay (default)
New connections: new command python -m edge.behaviour_sim; it imports the real controller modules and helpers from soil_sim.py; the live controller does not import it
Docs updated: STATUS, edge/README.md
Suggested commit message: Edge: actuator behaviour simulation with random sensors, safety checks and bench table
Next step: run the 8 actions with pumps unpowered, then decide what Stop should do in a dry zone
```

## 3. Edge – 15 min Stop hold (25 Dec, afternoon)

Pasted 2026-12-25 13:40. Records-chat notes: the behaviour simulation was committed at 12:16. DECISIONS.md row 2026-12-25: "Decided (Mostafa): Stop pauses automatic watering for 15 minutes (a command from a person still works). Water refill start stays 25 % (replaces the 20 % of 2026-12-23)".

```text
Session name and date: Edge: 15 min Stop hold, 2026-12-25
Goal: Stop must keep automatic watering off for 15 min in all zones
Outcome: done (offline; not yet on the Pi)
Files changed:
  edge/edge/main.py - the Stop hold: start, save, restore, end, log, status line
  edge/edge/soil_sleep.py - passes its clock on to the controller
  edge/edge/behaviour_sim.py - refill start 25 %, new 15 min check, false alarm corrected
  edge/tests/check_main.py - 6 new hold tests
  edge/tests/check_behaviour.py - 2 new tests; random runs must now have no faults
  edge/README.md - describes the hold
  docs/STATUS.md - new entry; earlier entry corrected
Files added: none. Files deleted or moved: none.
Where the work is: main folder, branch main, not committed
Tests:
  check_main 59/59 (run in parallel parts), check_behaviour 12/12, check_cloud 37/37, check_ble 20/20, check_service 8/8, check_soil_sleep 25/25
  check_storage, check_sync, check_simulator, check_heartbeat pass
  behaviour_sim, 300 seeds (2512-2811), refill start 25 %: all 7 checks and the 8 table actions pass
  Hold switched off, 100 seeds, refill start 20 %: stop_all fails in 16 runs, as it should
  check_api and check_auth not run: they need the real backend
Verified on real hardware or live server: none
Not verified: the copy to the Pi, the hold and restart on the real Pi, and the 8 bench actions
Issues:
  Stop restarted watering in a dry zone: solved
  False alarm in the stop_all check (seed 2544): solved
  Automatic refill hold is lost on a restart: open
  Manual valve stays open while P2 runs, "P2 off" ignored during a refill, manual P2 ignores 90 %, commanded run without a soil reading: open
Decisions:
  15 min for all zones, also when idle, started again by a new Stop, kept across a restart, app commands allowed (Mostafa)
  Refill start 25 % (Mostafa)
  Refill hold after Stop stays at 10 min (default)
  An unreadable saved hold counts as a full 15 min (default)
New connections: the controller saves stop_hold_until in its SQLite settings; no new commands or endpoints
Docs updated: STATUS and edge/README.md. DECISIONS already had both decisions. ARCHITECTURE and WALKTHROUGH don't mention the 15 min hold yet
Suggested commit message: Edge: Stop holds automatic watering for 15 min in all zones, kept across restarts; behaviour sim at 25 % refill start
Next step: copy to the Pi, then test Stop in a dry zone and a restart during the hold
```

## 4. Backend + edge + app – water tank refill levels from the app (25 Dec, late afternoon)

Pasted 2026-12-25 15:41. Records-chat notes: commits 14:02 (Stop hold also covers automatic refill, 15 min) and 15:10 ("Edge: refill 20 to 80 %, manual test tools for typed sensor values", planning chat; no report reached this chat, see STATUS.md). DECISIONS.md: "Decided (Mostafa): P2 refill starts at 20 % and stops at 80 % (was 25 % and 90 %; replaces 'refill start stays 25 %'). Tank-empty rule unchanged" - set during the bench test. The known 20-25 % gap is back; a start level of 25 % or more closes it.

```text
Session name and date: Water tank refill levels from the app (backend + edge + app), 2026-12-25
Goal: Let the app change the tank levels where P2 starts and stops, defaults 20 % and 80 %.
Outcome: done (code and laptop tests; not deployed, as asked)
Files changed:
  backend/app/control.py - refill_levels table, GET/PUT route with validation, levels added to the Pi config and its version hash
  backend/README.md - route table line
  edge/edge/cloud.py - checks the levels, stores them, and re-reads the config after an edge update
  edge/edge/main.py - loads and applies the levels, changing only start and stop
  edge/edge/ble_sensors.py - keeps the app's levels when BLE sensors are used
  edge/edge/tank_rules.py - comments only
  edge/deploy/README.md - corrected the old 25/90 text and added the new behaviour
  edge/tests/check_cloud.py, edge/tests/check_ble.py - new tests
  app/lib/screens/tank_screen.dart - "Refill levels" button
  app/lib/services/irrigation/irrigation_service.dart, api_irrigation_service.dart - load and save the levels
  app/lib/services/irrigation/simulated_irrigation_service.dart - automatic refill at 20/80
  docs/ARCHITECTURE.md, docs/STATUS.md
Files added:
  app/lib/models/refill_levels.dart - model and limits
  app/lib/screens/refill_levels_screen.dart - "Water tank refill" screen
  app/test/refill_levels_test.dart - app tests
  backend/tests/test_refill_levels.py - backend tests
Files deleted or moved: none
Where the work is: main folder, branch main, not committed
Tests:
  backend pytest 198/198 (19 new), run with the system Python
  check_cloud 42/42 (5 new), check_ble 21/21 (1 new), check_main 60/60, check_service 8/8, check_soil_sleep 25/25, check_behaviour 13/13
  storage, sync, simulator and heartbeat checks pass
  flutter test 198/198 (16 new); flutter analyze 9 deprecation infos, no errors or warnings
Verified on real hardware or live server: none
Not verified: backend on alpha and production; edge code on the Pi, with a restart while the cloud is off; the screen on a phone; P2 starting and stopping at changed levels
Issues:
  BLE setup replaced the refill logic and would have dropped the saved levels: solved, levels are applied again.
  If the backend is updated before the Pi, the Pi would have treated the config as unchanged and skipped the levels: solved, it reads the config again.
  backend/.venv has no PyJWT, so the backend tests cannot run there: open (system Python used).
  Bare pytest also runs tools/refill_test.py: open.
Decisions:
  Defaults 20/80, the limits, and "saving starts nothing by itself" (Mostafa)
  Routes are /devices/{id}/refill-levels with start_pct and stop_pct (default)
  One bad value rejects the whole config, zone thresholds included, as it already worked for zones (default)
  Cloud levels win over ble_nodes.json (default)
  The stop level also applies to "Refill tank" in the app (default)
  Simulated mode refills by itself, waits 15 min after Stop, and does not refill by itself when auto mode is off (default)
New connections: App to backend GET/PUT /devices/{id}/refill-levels; backend to Pi: refill inside GET /devices/{id}/config; edge main.py imports stored_refill_levels from cloud.py; ble_sensors.install() calls Controller.apply_refill_levels; Tanks screen opens the new screen
Docs updated: STATUS, ARCHITECTURE, backend/README.md, edge/deploy/README.md. PLAN and DECISIONS not touched.
Suggested commit message: App, backend, edge: water tank refill levels (P2 start/stop) set from the app, default 20/80 %; simulated mode uses them
Next step: raise the backend version and deploy it, copy edge/ to the Pi, and build the APK. With the pumps unpowered, save new levels and look for "refill 20/80 -> ..." in the Pi's events.
```
