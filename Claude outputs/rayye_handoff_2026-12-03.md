# Rayye – handoff for a new planning chat (as of Thu 2026-12-03, ~14:40 Cairo)

Paste this whole file as your first message. Then add the funder-meeting outcome at the bottom (section 11).

## 1. Who and what
- Mostafa, mechatronics student at AAST. Group graduation project, **Rayye Smart Irrigation System**. He does ALL the software and firmware alone; four teammates do the hydraulics and electrical work.
- Funder-backed (QUATTRONIX), check-ins every Thursday. Whole system due about **2026-12-20**. The 3 Dec check-in was talk-only (no live demo).
- This chat is the "master" Planning chat. Real work runs in Claude Code sessions (desktop app, Code tab). The repo docs are the shared state: `docs/STATUS.md`, `PLAN.md`, `DECISIONS.md`, `HARDWARE.md`, `ARCHITECTURE.md`, `RUNBOOK.md`, `SERIAL_PROTOCOL.md`, `WALKTHROUGH.md`.
- Repo: `D:\Me\Uni\Senior Project\Rayye` (GitHub `Mostaff523/Rayye`), branch main.

## 2. Standing rules (always apply)
1. When telling him what to do, give a **numbered step-by-step guide that explains what each step does and why**.
2. **Claude never commits, pushes, merges, rebases or opens/merges PRs.** Claude edits files only; Mostafa does every commit and push. Suggested commit messages must NOT include a `Co-Authored-By: Claude` line.
3. **Work ahead of schedule:** when a task finishes, propose the next unblocked item and pull later work forward.
4. Keep secrets (tokens, passwords, keys) out of chats and git. He types credentials only into a script's own prompt.
5. Supabase is not used. Firebase Auth is kept.

## 3. Architecture
- Flutter app -> FastAPI + SQLite backend on an Azure VM -> Raspberry Pi 4 edge controller (`rayyeport`, user `mostaff523`, `~/rayye`) -> Arduino Mega relay driver -> pumps and valves. 4 ESP32 sensor nodes report to the Pi over BLE advertising.
- **The Pi is the decision-maker and enforces all safety.** The cloud holds config, history, alerts and the command relay; it cannot switch outputs.
- Command path: the Pi polls `GET /devices/{id}/commands` every ~5 s, ACKs by POST (TTL 120 s default, 10–600 s allowed), uploads telemetry in idempotent batches every ~10 s (<=500 records, ids `<edge uuid>-<row id>`). ACK `done` means the run STARTED, not finished.
- Command types: `water_zone`, `stop_all`, `set_actuator` (P1 and MV1 refused), `reset_lockout`, `refill_tank` (duration_s 1–300; 409 while P2 disabled; rejected in lockout).
- Hydraulics (confirmed): P2 = submersible pump in a simulated well; P1 = centrifugal main pump. SV1 = water-tank outlet, SV2 = fertigation-tank outlet, both feed P1. Then MV1 (Tuya motorised valve) -> flow meter (YF-S201C, 450 pulses/L until a bucket test) -> SV3 Zone 1 / SV4 Zone 2. 2 soil sensors per zone. Never SV1 and SV2 together.
- Hard interlocks (Pi, `edge/edge/interlocks.py`): never SV1+SV2; P1 only with exactly one source valve, MV1 open and >=1 zone valve. **The Mega does NOT check this** (known gap; optional firmware second layer).
- Ordered shutdown: pumps off -> 1 s -> valves -> master relay (Pi and Mega both).
- Sensors: ESP-1 Zone 1 soil, ESP-2 Zone 2 soil, ESP-3 tank station (water + fertigation ultrasonic), ESP-4 spare (same firmware). Flow meter on the Mega (D2). No level sensor in the well. Raw readings are broadcast over BLE; calibration and percent conversion are on the Pi.
- P2 refill: automatic at tank <=25 % until 90 %, 300 s hard cap then 600 s rest; no overlap with a zone run; `stop_all` holds auto refill off 600 s (a manual `refill_tank` is still accepted). Tank rule: empty <15 %, resume >25 %, no reading for 60 s = empty. The 600 s hold-off and "no overlap" are MY placeholders, not his decisions.

## 4. Versions and state (verified vs not)
**Verified:**
- Backend **0.4.0-alpha.5** on the Azure alpha container `rayye-alpha` (127.0.0.1:8001, reached via SSH tunnel); Firebase ID-token auth (project `rayye-4de2f`) with a UID allowlist; 79 tests. **Production (`rayye-api`) still runs 0.3.2.**
- Command path app -> cloud -> edge -> (simulated) Mega verified for water_zone, stop_all, set_actuator, interlock refusal, lockout and reset_lockout, refill_tank.
- Flutter app on a real Android phone against alpha: login persists, dashboard Online with live data, Refill button works ("Refilling…"). 46 app tests.
- Mega firmware 0.3.0 (PROTO=2): 80/80 host tests; **34/34 bench tests on the real relay board (1 Dec, no loads)**; ALLOFF -> pump off +14 ms, valves+master +1045 ms; link watchdog ~3.0 s. 6-ch relay board is active-LOW (confirmed); 1-ch master relay polarity still TBD.
- Edge tests re-run 2 Dec: check_main 41/41, check_cloud 25/25, check_ble 18/18, check_service 6/6.
- CI (GitHub Actions `tests.yml`): Backend (py 3.12 and 3.14.3, `pytest tests`), Edge (4 suites), App (analyze + test). **Latest run result not confirmed by me: check the Actions tab.**
- No-flow (dry-pump) lockout is ON by default with a real Mega (`--port`); `--bench` turns it off for dry bench runs only (remove before water goes in). Lockouts persist across restarts on real hardware.

**Not done:** real Pi bring-up (laptop stands in for the Pi), real sensors, ESP32 boards flashed/wired and calibrated, real MV1 Tuya driver (`edge/mv1_tuya.py` is a simulated placeholder), flow-meter bucket test, separate 5 V relay-coil supply (the Mega's USB serial locked up once on the bench; Pi browned out once on 29 Nov), 30-min soak, production deploy, per-device tokens, remaining app screens (actuators, per-zone stop, thresholds, clear alerts).

## 5. ESP32 status (this morning)
- Firmware: `D:\Me\Uni\Senior Project\Rayye\firmware\esp32\rayye_node\rayye_node.ino` (+ `config.h`), v0.1.0, one sketch with build flags `-DRAYYE_ROLE=ROLE_SOIL|ROLE_TANKS -DRAYYE_NODE=1..3`. Compiles on esp32 core 4.0.0 (needs >=4.0).
- Soil pins 32/33 (ADC1); tank ultrasonics trig 25/26, echo 34/35 through a 5 V -> 3.3 V divider.
- **First flash attempt FAILED:** `Failed to connect to ESP32: Wrong boot mode detected (0x13)` on COM4, tried BOOT hold, EN tap and a different USB port. A Code session ("ESP32 BLE connection test") compiled both roles and installed `bleak 3.1.0` into `edge\.venv`; scan script is `%TEMP%\rayye_ble_scan.py`; it was waiting for a successful flash for steps 3–5 (serial, BLE scan, reader test). The board had a stock Bluetooth Classic example on it.
- Next: try another of the 4 boards and a known data USB cable; `UploadSpeed=115200`; check the BOOT button/auto-reset circuit. Then run the Code prompt steps 3–5 and `--sensors ble`.

## 6. Repo and git state
- Last commit seen on main: 2026-12-02 09:58 "Docs: walkthrough matches main". Nothing committed since.
- **Uncommitted:** `docs/STATUS.md` and `docs/PLAN.md` (I updated them on 3 Dec: test counts, ticks, app section, login bug, safety fix, CI). Commit with e.g. "Docs: update STATUS and PLAN for 2026-12-03". Also uncommitted app/ and docs/ changes that predate that.
- **Login fix NOT in main:** `app/pubspec.yaml` still has `firebase_auth: ^4.10.0` (locked 4.16.0 vs platform_interface 7.3.0 mismatch causes the "Authentication error" dialog after a successful sign-in on a FRESH login; an existing session works). Fix prepared by Claude Code session A: upgrade to 4.20.0, rebuild, phone test (log out, log in).
- **TEMP logging still in** `app/lib/services/auth/firebase_auth_provider.dart` (lines 2, 82, 86). Remove with `git restore app/lib/services/auth/firebase_auth_provider.dart` AFTER the login fix works. **Do not `git add -A` before that.**
- Claude Code worktree isolation keeps putting sessions in `.claude\worktrees\...`; workaround: ask each session to copy its changes into main (uncommitted). Remove old worktrees once everything is in main.

## 7. How to run the live stack (laptop stands in for the Pi)
1. Tunnel (cmd, leave open): `ssh -N -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" -L 8001:127.0.0.1:8001 Mostaff@172.213.8.181`
2. Edge (PowerShell): `cd ...\Rayye\edge`; `.venv\Scripts\Activate.ps1`; `$env:API_BASE_URL="http://127.0.0.1:8001"`; `$env:API_TOKEN=(Get-Content -Raw "$env:USERPROFILE\.rayye\alpha_token").Trim()`; `$env:SIMULATION_MODE="true"`; `$env:DEVICE_ID="rayyeport"`; `python -m edge.main --cloud --duration 3600`. Only ONE edge may poll as `rayyeport`. Check status lines scroll and no "API_BASE_URL is empty" warning.
3. Phone: `$env:Path += ";D:\AndroidSDK\platform-tools"`; `adb devices` (not `unauthorized`); `adb reverse tcp:8001 tcp:8001`; open the installed app (or `flutter run` with `--dart-define=RAYYE_BACKEND=api`, `RAYYE_API_BASE_URL`, `RAYYE_DEVICE_ID`).
4. Firebase ID token (~1 h) for scripts: `python backend\tools\get_firebase_id_token.py` (prompts for the password; saves to `%USERPROFILE%\.rayye\firebase_id_token`).
5. Dry bench with the real Mega on COM3: `python -m edge.main --port COM3 --bench --duration 1800`. Coils need a separate 5 V supply first (remove the JD-VCC jumper; coil supply GND to JD-VCC GND only).

## 8. Environment facts
- Windows laptop; PowerShell vs cmd differences (`Select-String` PowerShell-only; `findstr` in cmd). Quote paths with spaces. `Set-ExecutionPolicy -Scope Process Bypass`. Keep `GRADLE_OPTS` -> `C:\gtmp`.
- Android SDK `D:\AndroidSDK` (adb not on PATH). arduino-cli at `%LOCALAPPDATA%\Programs\arduino-cli\arduino-cli.exe`, data dir `D:\arduino15`.
- **The laptop is very low on disk space**: the Claude desktop Linux shell fails to start (needs ~17 GB). I could only read files via staging and write via `device_commit_files`. Free space (C:) before anything that needs the shell.
- Uni Wi-Fi blocks GitHub pushes and `firebaseapp.com`; the Azure VM is reachable from uni. Use mobile data when blocked.

## 9. Open decisions (his to make)
- Fertigation trigger (when SV2 instead of SV1); further interlocks; valve/pump voltages and currents (relay rating, supply sizing); soil sensor model and calibration (placeholders dry 2900 / wet 1300); ultrasonic model (JSN-SR04T assumed); flow-meter calibration; 1-ch master relay polarity; whether the 600 s `stop_all` hold-off and "no overlap" defaults are right.
- Fallbacks already decided in PLAN.md: BLE unreliable -> ESP32 over Wi-Fi; MV1 unreliable -> plain motorised ball valve on a relay; Flutter late -> 3 screens only; bed install late -> bench-rig demo.

## 10. Plan and next steps (pull forward, he commits)
Schedule target: install on the bed by ~14 Dec, 48–72 h soak, per-device tokens + production deploy by ~17 Dec, buffer 18–20 Dec.
1. Commit STATUS/PLAN; confirm CI green; apply the login fix, remove TEMP logging, commit `app`.
2. Flash the ESP32 nodes (another board/cable), run the BLE tests, then `--sensors ble`.
3. Pi bring-up: follow `edge/deploy/README.md` (systemd, `.alpha_token`); clear the old alpha token from the Pi's shell history; 5.1 V 3 A Pi supply; register `rayyeport` on production.
4. Separate 5 V relay-coil supply, 1-ch master polarity, 30-min dry soak (`--bench`).
5. Real MV1: `tinytuya scan`, write the real driver (fallback: relay valve). Flow-meter bucket test.
6. "Stop refill" button in the app (visible while "Refilling…", sends `stop_all`).
7. Remaining app screens; deploy 0.4.x to production; optional Mega-side SV1/SV2 interlock.
8. Re-verify later: `stop_all` during a refill, the automatic 25 % trigger, the 300 s cap, the "Watering…" label on the phone.
9. Housekeeping: make the repo private; delete/pause the Supabase project; remove old worktrees.

## 11. Funder meeting 3 Dec – outcome (Mostafa: fill this in)
- What they said / asked / decided:
- Any change to the 20 Dec date or to what must be shown on the day:
- Anything they will provide (power supplies, attendance at the first real watering):

## 12. Other artifacts from this chat
- Funder pack (talk track, Q&A, safety points, plan): https://claude.ai/artifact/KXoad79hgTpDsVtRtT8ayc
- `rayye_safety_code.md` (verbatim code for the interlocks, ordered shutdown, command expiry and Mega boot/watchdog/SET guard).
- Test counts to quote: backend 79, edge 41+25+18+6, app 46, Mega host 80, bench 34.
