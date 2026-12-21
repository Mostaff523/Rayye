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
