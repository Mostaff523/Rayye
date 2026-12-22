# Rayye – session reports, 22 Dec 2026

## 1. Firmware – ESP32 OTA updates (22 Dec)

Pasted 2026-12-22 15:55. Records-chat check (with g++): `check_ble.py` line 141 still has the comment-matching bug, so check_ble fails at test 3 wherever g++ exists (CI). With the line changed to match `data.setFlags` / `data.setManufacturerData` / `data.setName` it passes 20/20, and the host build shows the adverts unchanged (tanks 11-byte payload / 27-byte advert, soil 15 / 31). The version check (line 99) already expects 0.3.0. No `secrets.h` exists in the repo folder yet.

```text
Session name and date: Firmware, ESP32 OTA updates, 2026-12-22
Goal: Add OTA updates to rayye_node for SOIL node 1 and TANKS node 3, as firmware 0.3.0, with no change to the BLE adverts.
Outcome: partly done. The code, upload helper and docs are finished and compiled. The advert gap is not measured, and check_ble needs a one-line edit.

Files changed
config.h: version 0.3.0, 45 s window setting, secrets.h include with a clear error if it is missing, new compile line.
rayye_node.ino: starts the OTA window at the end of setup(), records advert gaps, prints a firmware tag at boot.
HARDWARE.md: ESP32 section now covers secrets.h setup, the compile line, the first flash by USB, and OTA steps.
STATUS.md: one new entry, marked "compiled only, not tested on hardware".

Files added
ota_window.h: Wi-Fi and OTA window, in its own task below the sensor loop's priority.
secrets.example.h: credentials template.
.gitignore: ignores secrets.h and compiled images, which contain the credentials.
ota_upload.py: upload helper. It reads the password from secrets.h and refuses an image built for another node.

Files deleted: none

Flash size (core 4.0.0, min_spiffs; it does not fit the default 1,310,720 B slot)
Role   Sketch       OTA slot     Used
SOIL   1,757,308 B  1,966,080 B  89 %
TANKS  1,751,932 B  1,966,080 B  89 %

Tests
Builds: both roles compiled with dummy credentials and no sketch warnings. Without secrets.h the build fails and points to secrets.example.h.
check_ble: exit 1 at test 3 as it stands. With only the version string changed in memory, it passes 20/20. Its PC build of the advert payload code was skipped, because there is no g++ on this laptop.
Other suites: check_main 51/51, check_cloud 31/31, check_service 8/8; storage and simulator passed.
Not run: check_auth stopped at "API token not configured". check_heartbeat not run with the project environment; check_api and check_sync not run.
Upload helper: tested only against a fake node on localhost. A correct upload worked, and a wrong password and a wrong-node image were refused.

Not verified
Longest advert gap: by design about 2 s, against the 15 s target. The node prints the real figure when the window closes. It measures the time between new readings going out, not what the Pi receives.
On a board: Wi-Fi and BLE running together, free memory, and a real upload.

Issues and cautions
Tank readings may be wrong or missing during an upload, so update only when no zone is running.
An image that crashes at boot is not rolled back; recover it by USB.
Windows Firewall must allow Python on TCP port 45454.

Next steps
Create secrets.h from the template.
Compile, then flash each board once by USB with min_spiffs (commands in HARDWARE.md).
Read the "longest advert gap" line on serial, then try one OTA upload.

Suggested commit message: ESP32 0.3.0: OTA update window after boot, upload helper, min_spiffs; docs
```

## 2. Planning chat – relays from the phone, first OTA, Pi undervoltage (22 Dec, evening)

Pasted 2026-12-23 00:48. Records-chat check: `check_ble.py` line 99 expects 0.3.0 (done), but line 141 still has the comment-matching bug, so check_ble fails at test 3 wherever g++ exists. `secrets.h` and `build/` now exist in `firmware/esp32/rayye_node/`; both are covered by its `.gitignore`.

```text
Rayye session report, 2026-12-22 (@Mostaff)
Summary
Every relay output was driven from the phone app with no loads and no water. The soil node then took a firmware update over Wi-Fi. A Raspberry Pi undervoltage fault appeared during relay switching; the fix is not yet verified.
Work was done by Mostafa on the hardware, with a planning chat and one firmware coding session. All changes are uncommitted unless Mostafa committed them since.

Verified today
Arduino Mega: flashed with firmware 0.3.0 from the laptop (flashing from the Pi timed out). Evidence: boot message seen.
Relay mapping: SV1 water tank CH5, SV2 fertigation tank CH6, SV3 zone 1 CH4, SV4 zone 2 CH2, P1 CH1, P2 on the 1-channel relay. Evidence: clicks and valves reported by Mostafa.
Phone app control: manual SV1-SV4 and P2, a zone run with P1, and Stop all worked. Evidence: reported by Mostafa; no timings measured.
Tanks node 0.3.0: flashed over USB, joined Wi-Fi, opened its update window, readings continued. Evidence: serial log, water 220-259 mm; fertigation sensor not wired (65535).
Soil node 0.3.0: over-the-air upload reached 100 %. Evidence: upload helper output.
Decision (Mostafa): no master supply-cut relay. The 1-channel relay now drives the refill pump (P2).

Problems and fixes
Mega USB link dropped when relays switched - cause: Pi undervoltage (get_throttled=0x50000) - state: separate coil supply in place and a 5 V 3 A charger chosen (reported); no retest reported.
First SET SV1 1 answered NAK BADARGS - cause not established - later commands worked.
Tanks firmware build failed - values in secrets.h had no quotes - fixed; build succeeded.
Soil over-the-air upload: no response after login - likely Windows Firewall blocking TCP 45454 - a later upload succeeded.
Version test check_ble failed - it still expected firmware 0.2.0 - line updated to 0.3.0; suite not re-run afterwards.

Files changed
Firmware 0.3.0 (over-the-air updates): config.h and rayye_node.ino changed; ota_window.h, secrets.example.h, .gitignore and tools/ota_upload.py added.
Tests: edge/tests/check_ble.py, one version line.
Docs: STATUS.md and HARDWARE.md (relay map, power fault, update steps), DECISIONS.md (no master relay), PLAN.md (relay line).
The firmware session reported check_main 51/51, check_cloud 31/31 and check_service 8/8. check_ble passed 20/20 with the version line changed in memory. check_auth, check_api, check_sync and check_heartbeat were not completed or not run.

Open items and next steps
1. Retest the Pi power: no undervoltage and no USB drops while switching relays.
2. Run the relay drop test (watchdog switches everything off) and time the 3 s valve lead.
3. Copy the new edge code to the Pi and confirm the four soil values arrive.
4. Calibrate the soil sensors; raise and calibrate the tank sensors; wire the fertigation sensor.
5. Record the soil node readings and the advert gap for both nodes; test an over-the-air upload on the tanks node.
6. Set up and test MV1, calibrate the flow meter, decide on an E-stop, then run with water.
Housekeeping: replace the update password if the one shown in a screenshot is still in use. Remove the Rayye OTA firewall rule once it is no longer needed. The delivery date is still unconfirmed.
```
