# Rayye – session reports, 24 Dec 2026

Pasted 2026-12-24 10:47 (two reports). Records-chat notes:
- Git log since the last record: four commits on 23 Dec at 19:43 (app fertigation tank; "ESP32 tanks: accept readings down to 40 mm"; "Edge: send telemetry every 5 s"; "Docs: tank settings, relay map, test records 2026-12-23"). No session reports reached this chat for the tanks and telemetry changes.
- HARDWARE.md now lists SV3 = D25 / 6-ch CH2 and SV4 = D24 / 6-ch CH4; the 22 Dec report said SV3 CH4 and SV4 CH2. Confirm on the bench.
- The NOZONE path closes the valve straight after P1 with no 1 s gap; the 1 Dec shutdown decision uses 1 s between pumps and valves.

## 1. App – custom refill time (24 Dec)

```text
Session name and date: App: custom refill time, 2026-12-24
Goal: Let the user type a refill time in seconds (1-300) on the Tank screen, keeping the preset chips.
Outcome: done (in code and tests; not tried on a phone)
Files changed:
  app/lib/screens/tank_screen.dart: added the custom field; an invalid value shows an error and disables "Refill tank"; tapping Refill closes the keyboard; the text under the button shows times like 90 s correctly.
  app/lib/services/irrigation/irrigation_service.dart: the Manual screen's time check now accepts a different maximum (still 600 s by default, 300 s for refill).
  app/test/tank_screen_test.dart: 4 new tests (typed value and presets, 1 and 300 s, bad input, rejection visible at 360 x 640).
  docs/STATUS.md: one new line under "Where things stand".
Files added: none. Files deleted or moved: none.
Where the work is: main folder, not committed. docs/HARDWARE.md, two firmware files and another line in docs/STATUS.md were already modified before the session and left as they were.
Tests: flutter test 144/144 passed; flutter analyze 9 info-level deprecation notes, no errors or warnings
Verified on real hardware or live server: none
Not verified: the screen on a real phone (360 x 640 only in widget tests, no on-screen keyboard); a real rejection from the Pi (e.g. with --no-refill); a typed time actually running P2; APK not built.
Issues: first test run failed to compile because of a leftover const in the time check; removed it and all tests passed.
Decisions:
  Range 1-300 s, error instead of clamping, keep the chips, keep refill_tank, no backend or edge changes (Mostafa)
  Reuse the Manual screen's time check and field style (default)
  The rejection warning stays where it was and still clears after 20 s (default)
  Disable the field while a refill is being sent or running, like the chips (default)
  60 s stays the preselected chip (default)
New connections: none (tank_screen.dart now also uses ManualDuration from a file it already imported)
Docs updated: STATUS only
Suggested commit message: App: custom refill time (1-300 s) on the Tank screen
Next step: build the release APK and try the field on the phone, including one refill while the Pi still has --no-refill, which should show the rejection without running the pump.
```

## 2. Mega firmware – P1 zone interlock (24 Dec)

```text
Session name and date: Mega P1 zone interlock (firmware), 2026-12-24
Goal: Make the Mega itself allow P1 only while SV3 or SV4 is on.
Outcome: done (offline only; not flashed, as asked)
Files changed:
  firmware/mega/rayye_mega/config.h - version 0.4.0; zone-valve and needs-zone columns in the output table; Mostafa's SV3=D25 / SV4=D24 edit kept
  firmware/mega/rayye_mega/rayye_mega.ino - the interlock, in the SET handling only
  firmware/mega/host_test/test_protocol.cpp - new interlock tests; older tests that ran P1 with no zone valve adjusted
  firmware/mega/host_test/stubs/Arduino.h - records pin writes so the switching order can be checked
  firmware/mega/tools/bench_test.py - SV3 on whenever P1 runs; new refusal and event checks
  firmware/mega/README.md - bench steps, safety rule, pin map, version
  docs/SERIAL_PROTOCOL.md, docs/HARDWARE.md, docs/STATUS.md
Files added: none. Files deleted or moved: none.
Where the work is: main folder, not committed
Tests:
  Host test - 115/115; three deliberately broken firmware copies were each caught
  Mega 2560 compile - OK, 6,968 B flash, no warnings from our code
  bench_test.py against the compiled firmware on the PC - 38/38
  walkthrough.py the same way - ran to the end; no change needed because P1 already runs with SV3
  check_main - 51/51, and 51/51 with the rule patched into the Python Mega in memory
  Edge MegaLink against the compiled 0.4.0 firmware - handshake, new NAK and new event OK
Verified on real hardware or live server: none
Not verified: flashing 0.4.0; bench_test.py on the real board; the SV3/SV4 pin swap on the relays; the Pi running with 0.4.0
Issues:
  g++ is no longer on the laptop, although the README says it is. Host test built with the Android NDK's clang and run in WSL. Open: reinstall g++ or update the README.
  Another session was editing app/ and STATUS.md at the same time; its changes were left alone.
Decisions:
  P1 only with SV3 or SV4 on, and P1 off before the valve (Mostafa)
  Same name for both messages: NAK NOZONE and EVT NOZONE P1 (default)
  PROTO stays 2, because the current edge code would refuse a Mega with another number (default)
  Version 0.4.0 (default)
  The valve closes straight after P1, with no 1 s wait (default)
  MAXON and BUSY are reported before NOZONE (default)
New connections: two new Mega-to-Pi messages, NAK <id> NOZONE and EVT NOZONE P1; no new imports or endpoints
Docs updated: SERIAL_PROTOCOL, HARDWARE, STATUS and the Mega README. Not updated (out of scope): DECISIONS (needs a row; its 2026-11-30 entry says the Mega does not enforce interlocks), WALKTHROUGH, and the edge READMEs, which still say 0.3.0
Suggested commit message: Mega fw 0.4.0: P1 only with SV3 or SV4 on (NAK/EVT NOZONE), SV3=D25/SV4=D24; host tests, bench test, protocol docs (leave the three app/ files out of this commit)
Next step: flash 0.4.0 with loads off and run bench_test.py on the real board (expect 38 PASS). Then have an edge session mirror the rule in mega_sim.py.
```

## 3. Edge – remove MV1; Python Mega on 0.4.0 (24 Dec, afternoon)

Pasted 2026-12-24 14:52. Records-chat notes: both morning sessions were committed at 10:49. A search of the laptop code found MV1 still in the backend's actuator registry (`backend/app/control.py`) and in two app comments (`app/lib/models/actuator.dart`, `app/lib/screens/manual_control_screen.dart`).

```text
Session name and date: Rayye: remove MV1 from the system (edge session), 2026-12-24
Goal: Remove MV1 from edge/ and match the Python Mega to firmware 0.4.0.
Outcome: done (offline only; not on the Pi)
Files changed:
  edge/edge/main.py - MV1 control, options, waits, lockouts, status text and reporting removed
  edge/edge/interlocks.py - MV1 rule and argument removed
  edge/edge/mega_sim.py - reports 0.4.0, zone rule added, MV1 removed from the plant model
  edge/edge/service.py - old MV1 settings ignored and named in the journal
  edge/requirements.txt - tinytuya removed
  edge/README.md, edge/deploy/README.md - MV1 instructions removed, 0.3.0 corrected to 0.4.0
  edge/deploy/edge.service.env.example - MV1 settings removed
  edge/deploy/rayye-edge.service - comment only
  edge/tests/check_main.py - 4 MV1 tests removed, 6 tests added
  edge/tests/check_cloud.py, check_ble.py, check_service.py - updated for no MV1
  docs/STATUS.md - one new entry
Files added: none
Files deleted or moved: edge/edge/mv1_tuya.py deleted (still in git history)
Where the work is: main folder, not committed
Tests: check_main 53/53 (all tests, split across parallel processes), check_cloud 31/31, check_ble 20/20, check_service 8/8; check_storage, check_sync, check_simulator and check_heartbeat pass. A 25 s simulated run with old MV1 settings present completed a normal zone run (P1 on 3.1 s after the valves).
Verified on real hardware or live server: none
Not verified: the new code on the Pi, and with a real Mega on 0.4.0; the Python Mega against the compiled firmware (compared with the firmware source only); check_api and check_auth not run (they contact the live cloud); backend and app checked by reading only, their tests not run
Issues: check_main passed the 110 s time limit when run in one piece; split into parallel parts it takes about 40 s.
Decisions:
  MV1 removed, left unpowered and open (Mostafa)
  "Water path did not open in time" lockout kept at 38 s in total, now path_timeout_s 35 + the 3 s lead (default)
  Old MV1 settings produce a journal line instead of being silently ignored (default)
  A --mv1 flag in RAYYE_ARGS is an error, not ignored (default)
  Service stop timeout left at 60 s (default)
New connections: none new. edge.main no longer imports mv1_tuya, and the Pi no longer sends MV1 actuator_state to the cloud.
Docs updated: STATUS (own entry only). PLAN and DECISIONS not updated; the MV1 decision still needs a line in DECISIONS.
Suggested commit message: Edge: remove MV1 (left open, unpowered); Python Mega mirrors fw 0.4.0 zone interlock
Next step: Confirm MV1 is open, copy the edge code to the Pi, flash Mega 0.4.0 and run tools/bench_test.py with loads off (expect 38 PASS). The next unblocked laptop work is the backend and docs cleanup.
```
