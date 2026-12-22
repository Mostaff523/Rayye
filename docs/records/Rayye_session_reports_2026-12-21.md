# Rayye – session reports, 21 Dec 2026

Pasted by Mostafa on 2026-12-21 19:56 (verbatim). check_ble re-run by the records chat with the GPIO 36 config.h: 18/18.

## 1. Hardware chat – ESP32 sensor nodes and BLE link (17–21 Dec)

```text
Session name and date: Hardware chat, ESP32 sensor nodes and BLE link, 2026-12-17 to 2026-12-21
Goal (one line): Get the ESP32 nodes reading sensors and broadcasting over BLE to the Raspberry Pi, one stage at a time.
Outcome: partly done. The ESP32 side compiles, flashes and prints. Blocked on the Pi: it has not yet received a single BLE packet because bleak finds no Bluetooth adapter.
Files changed (path - what changed):
firmware/esp32/rayye_node/config.h - SOIL_PIN_A 32 to 36 (and the comment)
docs/HARDWARE.md - soil sensor rows in the inputs table and the wiring table, A on GPIO 36
Files added (path - purpose):
firmware/esp32/ble_test/ble_test.ino - sends a counting packet every second, node 9, no sensors
firmware/esp32/ble_test/ble_scan.py - Pi scanner for that one packet (node 9 and fixed values only)
firmware/esp32/ultrasonic_test/ultrasonic_test.ino - reads the two tank sensors to serial, no BLE
firmware/esp32/soil_test/soil_test.ino - reads the two soil sensors to serial, no BLE
firmware/esp32/soil_ble_test/soil_ble_test.ino - soil readings to serial and over BLE, node 9
firmware/esp32/soil_ble_test/ble_scan.py - Pi scanner for any Rayye node, prints node, seq, A, B, rssi
Files deleted or moved: none
Where the work is: main folder D:\Me\Uni\Senior Project\Rayye, no worktree. I ran no git commands and did not check git status; nothing was committed by me.
Tests run (suite - result): none of the repo suites (check_ble and others were not run). One ad hoc check: the packet layout of my test sketches decodes correctly with the repo's edge/ble_protocol.py (host check only).
Verified on real hardware or live server (what, how, key numbers):
ble_test compiled and uploaded to COM4 with arduino-cli (core 4.0.0), serial showed sent seq=0 to seq=6 (screenshot). This shows the board's BLE stack accepted the packets, not that anyone received them.
soil_ble_test compiled: 1,094,521 B (83 %), 42,408 B RAM (12 %). Its first upload failed because COM4 was busy; the outcome of the retry was not reported.
Ultrasonic, water sensor only: you reported it works with VCC on VIN (5 V). It gave invalid readings on 3.3 V with the 135 cm ethernet cable. No numbers were seen.
Not verified / still to test:
The Pi receiving any packet, and the Pi's Bluetooth adapter working at all
rayye_node (the real sketch) running on any board
Soil raw values in air, dry soil and water, and whether your sensors respond properly at 3.3 V (sensor model still unknown)
Fert ultrasonic sensor and the node-3 firmware path; the 135 cm cable layout fix
Two boards (esp32-1 and esp32-2) at once
The GPIO 36 change: not compiled and not run
Stages D to G: edge reader, calibration values in data/ble_nodes.json, range, 30-minute run
Issues met and how solved (or "open"):
Arduino IDE has no BLE.h: solved by using arduino-cli with the 4.0.0 core on D:
Access is denied on COM4: serial monitor holding the port; close it and retry
Blank serial monitor: press EN, check the right sketch was uploaded
scp from the wrong folder: solved with the full path
Ultrasonic invalid readings: sensors were on 3.3 V (and the divider is wrong at 3.3 V); moved to VIN, reported working
Pi BleakBluetoothNotAvailableError: open. Steps given (rfkill unblock, start bluetooth, bluetoothctl power on); result not reported. The Pi was shut down on 17 Dec.
Decisions made (mark each "mine" or "default"):
Soil sensor A on GPIO 36, B on GPIO 33: mine (option 1)
Test sketches use node 9, so the edge config ignores them: default
Use the real rayye_node firmware for the two-board test: default
Pi scans use the existing venv and stop rayye-edge first, cloud untouched: default
New connections between parts: none in the repo code. ble_scan.py runs standalone on the Pi with bleak from ~/rayye/.venv.
Docs updated: docs/HARDWARE.md only. docs/STATUS.md is not updated yet, and PLAN.md and DECISIONS.md are unchanged.
Suggested commit message (no Co-Authored-By line):
ESP32: soil sensor A to GPIO 36; add BLE, ultrasonic and soil bench-test sketches
Next step: Get one board seen by the Pi. On the Pi, run sudo rfkill unblock bluetooth, sudo systemctl start bluetooth, bluetoothctl power on, and if that fails, send sudo dmesg | grep -i -E "bluetooth|hci". Then run ble_scan.py against the board flashed with soil_ble_test. After that: second board as node 2, then soil calibration.
```

## 2. Master planning chat (15–21 Dec)

```text
Session report
Session name and date: Rayye master planning chat, 2026-12-15 to 2026-12-21.
Goal (one line): Support the manual-control and 3 s valve-lead changes, test the BLE sensors, and plan the soil sensor wiring.
Outcome: partly done. The planning and review are done, but the test results below are what you told me or pasted, and none was seen in the repo or on hardware by this chat. I edited no files in this period.
Files changed (path - what changed): none by this chat.
Files added (path - purpose): none.
Files deleted or moved: none.
Where the work is: the other sessions' work sits in the main folder D:\Me\Uni\Senior Project\Rayye. Their reports said uncommitted at the time. I don't know whether you have committed since.
Tests run (suite - result): none run in this chat. Reported by the other sessions: App flutter test 135/135 (114 existing + 21 new), flutter analyze 9 known infos, same as before; Edge check_main 51/51, check_cloud 31/31, check_ble 18/18, check_service 8/8.
Verified on real hardware or live server: you reported the BLE tests and the ultrasonic test are done ("Done with BLE tests, and the ultrasonic", 21 Dec). I have no details, so I can't give numbers or say what passed. Earlier, on 15 Dec, you tested a pump signal from the app via the laptop edge, but I never saw the final result. Nothing else is verified.
Not verified / still to test:
The 3 s valve lead on the Pi bench (valve relays click, P1 about 3 s later, abort at 1 s gives no P1).
The App's countdown and Stop (set_actuator off, stop_all fallback) on a phone against alpha.
Soil moisture sensors: the one-ESP32 wiring and the code change.
MV1, the flow meter bucket test and first real water.
The master relay or E-stop decision, the physical relay drop with an output on, and the separate coil supply with a 30-minute dry soak.
Alpha.7 deploy and production go-live.
CI status.
Issues met and how solved:
Both the App and Edge sessions edited docs/STATUS.md at the same time, and one reported it is now all LF. Open until you check git diff --stat -- docs.
A "Stop" on a refill's P2 or a zone valve isn't accepted by the Pi, so the App sends stop_all for any run it didn't start itself (a refill, a zone run, or its own run after an app restart). Solved by design and noted in the App report.
I couldn't open the ESP32 sketch on 20 Dec because the laptop bridge was disconnected, so the soil pin plan comes from my notes and not from the code.
The RAYYE_ARGS quoting fix was offered in the Edge session. I don't know if you accepted it, so treat it as open.
Decisions made:
Mine: all soil sensors go on one ESP32. The 3 s lead applies to every P1 start. P1 stays blocked from manual control (default, still unconfirmed by you).
Default (Edge session): max run time stays counted from P1 ON. Restore after a watchdog trip or reboot also waits 3 s. A wet or missing sensor stops an automatic run during opening. Path timeout +3 s.
Default (App session): custom time in whole seconds, presets 5 s / 10 s / 30 s / 1 min / 5 min, "Stop" or "Stop all" labels, and remaining time only for runs started in this app session.
Default (me): soil sensors on GPIO 32, 33, 34 and 35 (36 and 39 spare), powered from the 3V3 pin, with a shared ground. The ESP32 is powered through VIN, 5V or USB from a separate small 5 V supply of about 1 A.
New connections between parts:
App: set_actuator {actuator, on:false} with no duration, and stop_all as the fallback.
Edge: the new p1_lead_s setting inside _pump_allowed().
Planned and not built: each soil sensor reported as its own reading in the BLE advert, with a separate calibration entry per sensor in the Pi's data/ble_nodes.json.
Docs updated: none by this chat. docs/STATUS.md and docs/PLAN.md are stale in this chat's view (last updated by me on 12 Dec). The other sessions updated STATUS (App and Edge lines), HARDWARE (Start order) and DECISIONS.
Suggested commit message: none for this chat. Use the App and Edge messages from their reports; nothing in this chat needs a commit of its own.
Next step:
Tell me the soil sensor count and the zone for each sensor, and I'll write the Claude Code prompt for the ESP32 and Pi calibration change.
Do the Pi bench test of the 3 s lead and the phone test of the Stop button.
Paste the results here so I can update STATUS and PLAN with only what was actually verified.
```

## 3. Hardware bring-up chat – ultrasonic and valve/pump test sketches (10–18 Dec)

```text
Session name and date: Hardware bring-up chat, ultrasonic and valve/pump test sketches, report written 2026-12-21 (work done 2026-12-10 to 2026-12-18)
Goal (one line): Test the ultrasonic level sensor and the pump relay on their own, and prepare a valve and pump sequence test.
Outcome: partly done. The ultrasonic test is blocked because no echo has come back, and the valve/pump sketch has not been reported as run.
Files changed (path - what changed): none
Files added (path - purpose): none in the repo. These test sketches were written in chat only, for you to save outside the repo:
ultrasonic_test (ESP32): distance in mm, GPIO 25/34
valve_pump_test (Mega): master, SV1, SV3, then P1 for 10 s, with the valves left open until you send c
level_pump_test (Uno): pump off below 6 cm and on at 6 cm and above, with TRIG 9, ECHO 10, pump on pin 6
ultrasonic_raw (Uno): raw echo diagnostic
Files deleted or moved: none
Where the work is: no repo files were touched, so nothing is committed or uncommitted. I only read copies of config.h, the ESP32 node sketch, DECISIONS, PLAN and HARDWARE.
Tests run (suite - result, e.g. check_main 41/41): none. The edge suites were not run, because the Pi has not been started.
Verified on real hardware or live server (what, how, key numbers):
Component	Test	Result	Key numbers	Date
Ultrasonic sensor (model unknown)	Uno level-to-pump sketch, serial output	fail	Serial link works at 115200 (the first screen was garbled, the second readable). Every line reads no valid reading pump OFF. Target and its distance not reported.	2026-12-18
Ultrasonic sensor	Raw echo test (ultrasonic_raw)	no result reported	none	none
Ultrasonic + ESP32	ultrasonic_test sketch on GPIO 25/34	no result reported	You said it gave no distance. No serial line or cause was sent.	2026-12-10
Valve, pump, valve sequence on the Mega	valve_pump_test	no result reported	none	none
Pi, Mega link, relay board, soil sensors, flow meter, MV1, valves, pumps	Test order steps 1 to 3 and 5 to 10	not started	none	none
Not verified / still to test:
Whether the sensor produces any echo, and its model, blind zone and accuracy.
Whether the Uno relay polarity is active-LOW as assumed, and whether the relay clicks at the right distances.
The 1-channel master relay polarity, and the separate 5 V coil supply. The valve sketch turns on 4 relays at once, which is the 1 Dec USB lock-up condition.
The whole planned order, steps 1 to 10, with no pass reported.
The specs list I asked for on 10 Dec is unanswered:
Pi supply
relay contact ratings
valve and pump voltage, current and AC or DC
pump priming
MV1 model
soil sensor marking
tank depths
Issues met and how solved (or "open"):
Garbled serial output: baud mismatch. I told you to set the monitor to 115200, and the next screenshot was readable. Solved.
Ultrasonic gives no echo: open. It was the same symptom on the ESP32 on 10 Dec and on the Uno on 18 Dec, which points to the sensor, its wiring or its blind zone, not the boards. I haven't confirmed this.
A JSN-SR04T can't read 6 cm because its blind zone is about 20 cm. Your sensor model is still unknown, so this is open.
Decisions made (mark each "mine" if I decided it, "default" if you chose it):
Pins 9, 10 and 6, with 6 cm and 25 cm as the thresholds: mine.
Pump off below 6 cm and on at 6 cm and above, as corrected on 18 Dec: mine.
Pump stays on when the level is low, beyond 25 cm: default.
0.5 cm hysteresis, pump off when there is no echo, and a 5-minute cap on pump run time: default.
Relay assumed active-LOW on the Uno test: default.
Valve test uses SV1, SV3 and P1: default.
Test sketches kept as standalone files outside the repo: default.
New connections between parts: none
Docs updated (STATUS/PLAN/DECISIONS/others): none. STATUS.md is not updated, because nothing has passed that it could record.
Suggested commit message (no Co-Authored-By line): none, because no repo files changed.
Next step:
Run ultrasonic_raw with a flat board at 40 cm, and send me the sensor marking and a wiring photo.
Once the sensor gives an echo, do the dry relay-click check with the pump disconnected.
Work ahead on the Pi: send me your Pi supply label (item 1 of the specs list), so I can walk you through step 1.
The 20 Dec delivery date has passed. Tell me whether it moved so I can order the remaining steps.
```

## 4. Edge/firmware – 4-sensor soil node (21 Dec, evening)

Pasted 2026-12-21 21:35. Records-chat re-run (with g++): check_main 51, check_cloud 31, check_service 8 pass; check_ble fails test 3 ("name last": it finds setManufacturerData in a comment above setFlags); with the check matching data.setFlags / data.setManufacturerData / data.setName, 20/20 including the host build (tanks 11-byte payload / 27-byte advert, soil 15 / 31).

```text
Session name and date: Edge/firmware – 4-sensor soil node, 2026-12-21
Goal (one line): one ESP32 (esp32-1) reads 4 soil sensors and sends all four in one BLE advert; tanks unchanged; esp32-2 retired.
Outcome: done (offline only; the g++ host build was skipped because there is no host g++ on the laptop)
Files changed (path - what changed):
firmware/esp32/rayye_node/config.h - fw 0.2.0; role follows the node number; node 2 refused; format 1/2 defines; SOIL_PIN_1..4 = 32/33/34/35; 31-byte notes
firmware/esp32/rayye_node/rayye_node.ino - buildPayload sends N channels; 31-byte static_assert; 4-pin soil sampling with a per-sensor invalid value; tanks same packets; serial shows 4 labelled values; prints the advert size at boot
edge/edge/ble_protocol.py - decodes formats 1 and 2; rejects unknown formats and wrong lengths; Advert.channels tuple; size helpers
edge/edge/ble_config.py - default nodes esp32-1 (4 soil sensors) and esp32-3 (tanks); esp32-2 removed; validate() wants 4 channels for soil, 2 for tanks, no duplicate channels
edge/edge/ble_sensors.py - ignores packets whose channel count doesn't match the node; maps channels per sensor
edge/edge/ble_nodes.example.json - _comment text only (default nodes, esp32-2 retired)
edge/tests/check_ble.py - new and updated cases (see Tests)
docs/HARDWARE.md - soil wiring table (4 sensors, GPIO, zone); esp32-2 retired; old GPIO 36/33 text removed
docs/ARCHITECTURE.md - new "ESP32 → Pi BLE advert" item under Protocols (CRLF kept)
docs/STATUS.md - my lines only: new "ESP32 4-sensor soil node" entry, Go-live sensor line, old GPIO 36 note, "Waiting on Mostafa" soil line
Files added (path - purpose): none
Files deleted or moved: none
Where the work is: main folder D:\Me\Uni\Senior Project\Rayye, not committed (docs/PLAN.md and earlier STATUS edits were already uncommitted before this session)
Tests run (suite - result, e.g. check_main 41/41):
check_ble 20/20 (new: 4-channel round trip, one invalid of four, old format-1 tanks packet, esp32-2 ignored, unknown format rejected, 4-channel config validation, 31-byte size, one-sensor-invalid run)
check_main 51/51
check_cloud 31/31
check_service 8/8
arduino-cli SOIL 1,094,541 B / TANKS 1,089,345 B (83 %), no sketch warnings
arduino-cli -DRAYYE_NODE=2 refused as intended
Verified on real hardware or live server (what, how, key numbers): none
Not verified / still to test:
flashing, serial output, real ADC values on GPIO 32–35
the real advert length on air
Pi reception (bleak) and a --sensors ble run
the g++ host build of buildPayload (skipped, no host g++)
calibration
Issues met and how solved (or "open"):
no g++ and no arduino-cli on PATH: arduino-cli run from %LOCALAPPDATA%\Programs\arduino-cli; g++ still open (install WinLibs, or the PATH entry points to a missing folder)
first version of the new run test was wrong: fixed by invalidating the second sensor during the run
cloud node_id label esp32-<zone> in edge/main.py: open
Decisions made (mark each "mine" if I decided it, "default" if you chose it):
4 pins / zone map / esp32-2 retired / tanks unchanged (mine)
format 2 for soil, format 1 kept for tanks (mine, as suggested)
name kept in the advert, since it fits at 31 (default)
role follows the node number and node 2 refused at compile time (default)
packets with a mismatched channel count ignored; no duplicate channels in config (default)
no "nodes" block in the example file (default)
edge/main.py cloud label left unchanged (default)
New connections between parts (new imports, endpoints, commands, files talking to each other): none (check_ble now also reads the SOIL_PIN_*, ADV_FORMAT_* and ADV_MAX_LEN defines in config.h)
Docs updated (STATUS/PLAN/DECISIONS/others): STATUS (my lines), HARDWARE, ARCHITECTURE
Suggested commit message: ESP32 fw 0.2.0: one soil node with 4 sensors (GPIO 32-35, BLE advert format 2), Pi decoder/config for 4-channel soil, esp32-2 retired; tests and docs
Next step: flash esp32-1 and run the bleak scan (steps 1–5), then take dry/wet readings for SM1A–SM2B into the Pi's data/ble_nodes.json and do a --sensors ble dry run.
```

## 5. Planning chat – go-live (21 Dec, late evening)

Pasted 2026-12-21 22:00. STATUS.md (as left by that session, not yet committed) holds the commands and outputs behind it. Records-chat note: `check_ble.py` line 141 is still the old check, so check_ble fails wherever g++ exists (CI) until it is fixed.

```text
Session report (Mon 2026-12-21, planning chat)
Done and seen
* Backend alpha.7 is built and deployed to alpha and production, both showing 0.4.0-alpha.7. A DB backup was taken before each swap, and rayyeport is registered on production.
* Incident: the rollback command was run by mistake after a good production deploy, and it was fixed within about two minutes with no data change.
* The Pi runs the new edge code and heartbeats ONLINE to production with its own device token (no 401/403).
* The release APK is built and installed. On mobile data the phone showed Online, manual control answered "Mega link down" (correct, no Mega), and all screens opened.
* The one-ESP32, four-soil-sensor change is done offline: firmware 0.2.0, Pi decoder, tests (check_ble 20/20) and docs, with esp32-2 retired.
* The tanks ESP32 was flashed. The Pi received its BLE packet, the edge now runs --sensors ble --ble tanks, the water % changed from 93 to 100 as the sensor moved, and the app showed it.
Not verified
* Anything involving the Mega or a relay.
* Login from scratch, and the alerts and thresholds actions.
* The g++ host test of the firmware packet builder (skipped, no g++).
* The soil board, the fert sensor, and tank calibration (still placeholders).
Found: the 32 cm tank with the sensor on top can't use its full range, because of the 200 mm blind zone.
Suggested commit message: docs: record tanks BLE bring-up and tank geometry finding; ESP32 fw 0.2.0 4-sensor soil node
To finish tomorrow, in this order
1. Raise both tank sensors about 25 cm above the tank top, then take the empty, half and full readings with the scan, and put them in ~/rayye/data/ble_nodes.json on the Pi.
2. Wire the fert sensor (TRIG GPIO 26, ECHO GPIO 35 through the divider, 5 V) and check it reads on both serial and BLE.
3. Copy the new edge code to the Pi (README step 1), run check_ble there, then flash the soil board with -DRAYYE_NODE=1 and check four values on serial and in the scan.
4. Plug the Mega into the Pi (ls -l /dev/serial/by-id/), then run the 3 s lead bench test: valve relays click, P1 about 3 s later, and an abort at 1 s gives no P1. Keep loads and water off.
5. Soil calibration (dry and wet readings per sensor) and a --sensors ble run with both nodes.
6. Hardware still open: relay channel mapping, the relay drop test, E-stop and master relay, the separate 5 V coil supply with a 30-minute soak.
7. Housekeeping: the delivery date, clear the alpha token from the Pi's shell history, check CI on GitHub, update WALKTHROUGH and write the demo script, and fix RUNBOOK C7.
```
