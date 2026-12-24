# Rayye – Plan

## Delivery plan (written 2026-12-24 evening)
**Delivery:** no confirmed date; Mostafa will try for **Fri 2026-12-25 or Sat 2026-12-26**.
**Feature freeze until delivery (planning-chat proposal):** demo with the current always-on ESP32 firmware.

### Must do, in this order (needs hardware)
- [ ] Copy the new `edge/` to the Pi, clean `edge.service.env` (old MV1 lines out, `--no-refill` back), check the journal
- [ ] Power the ESP32 nodes away from the relay supply (they dropped out on it on 2026-12-24; laptop power worked)
- [ ] Confirm the teammates' plumbing and wiring are ready, and that someone can cut pump power by hand (no master relay)
- [ ] Outputs one by one, SV3/SV4 channels confirmed; relay drop test (Pi service killed -> Mega all off)
- [ ] Tank levels read correctly; decide the refill start level (20 % decided, Pi showed 25 %)
- [ ] First real water, watched: zone 1 and zone 2 runs from the app, stop button, then a refill
- [ ] Soil sensors: quick dry/wet calibration
- [ ] Demo rehearsal from the phone, start to finish

### Can do without hardware
- [ ] Demo script (what to show, what to say if something drops)

### After delivery
- Sleeping soil node: radio test for "stay awake", firmware, power source (simulation done)
- 15 s tank limit on the live controller (measure real reading gaps first)
- Cut-internet check of the outage log lines; sleeping-node simulation on the Pi
- Backend redeploy with the MV1 cleanup; per-device tokens; soak test

---

# Earlier plan (historical)

# Rayye – 3-week plan (2026-11-29 → ~2026-12-20)

Funder check-in every **Thursday**. _Ticked 2026-12-12._ Fallbacks are listed at the bottom.
Funder (QUATTRONIX): technical support only, no equipment; they attend the delivery. **The 20 Dec date is not confirmed - ask for a firm date.**

## Week 1 – by Thu 2026-12-03
- [x] Alpha backend deployed in isolation, Pi heartbeat through tunnel
- [x] Repo restructure (app/, backend/, edge/, firmware/, docs/)
- [x] Edge code copied into `edge/`
- [x] Backend auto-watering → monitoring-only (0.4.0-alpha.3, not yet deployed)
- [x] `edge/main.py` decision-maker – simulation, PROTO=2, interlocks, 26/26 checks (PR #3)
- [x] systemd unit + run on the Pi against the real Mega (2026-12-12: installed, `--bench --no-refill`, loads off, simulated sensors; Mega flashed with 0.3.0; not enabled at boot)
- [x] Mega firmware 0.3.0: protocol, ACKs, boot-safe OFF, watchdog, safe shutdown order – compiled, host tests (PR #2, #4)
- [x] Mega bench test on the real board (2026-12-01: 34/34, 6-ch relays active-LOW confirmed; 1-ch master polarity and a 30-min soak still open)

## Week 2 – by Thu 2026-12-10
- [ ] ESP32 + Pi BLE receiver: final layout 2 boards (esp32-1 = 4 soil sensors on GPIO 32-35, esp32-3 = both tank ultrasonics; esp32-2 retired). Firmware 0.2.0 and the Pi decoder for the 4-sensor soil node are done 2026-12-21 (offline tests only: check_ble 20/20, both roles compile). BLE tests reported passed by Mostafa (no numbers). Still to do: flash the Rayye sketch, see the 4-channel packet on the Pi, calibrate, a `--sensors ble` run
- [ ] Relays wired to SV1–SV4, pumps (MV1 removed 2026-12-24); manual test of each output (2026-12-12: coils click from the Mega, no loads, channel mapping and P1 not confirmed; master relay not fitted; separate 5 V coil supply and the soak still to do) | 2026-12-22: channel mapping done and every output (SV1-SV4, P2, P1 via a zone run) driven from the phone app; no master relay; Pi undervoltage and USB drops open; relay drop test not finished
- [x] Backend v0.4 (alpha.4, PR #5): actuators, command queue with ACK, telemetry batches from the Pi,
      Firebase ID-token verification – merged and deployed to the alpha container (alpha.5 on 2026-12-02; production still 0.3.2)
- [x] Edge cloud client for v0.4: command poller + telemetry uploader (PR #7, offline tests only)
- [x] `refill_tank` command (backend + app + edge) and automatic P2 refill rule; alpha.5 deployed, verified through the app
- [x] No-flow check ON by default with a real Mega; lockouts persist across restarts
- [x] GitHub Actions CI (backend, edge, Flutter); viva walkthrough doc
- [x] Flutter groundwork: Supabase/unused deps removed, service interface (PR #6)
- [x] Backend 0.4.0-alpha.6 deployed to alpha 2026-12-06: alerts and thresholds routes, `GET /devices/{id}/config`, per-device tokens (not used by a device yet)
- [x] Edge: real Tuya MV1 driver (fake-tested only), cloud thresholds poller, `.device_token` path (offline tests only)
- [x] Pi on alpha 2026-12-12: tunnel service, heartbeat ONLINE, cloud thresholds applied (shared token, no `.device_token` yet)
- [x] App live without the 8001 tunnel (2026-12-21): alpha.7 on alpha and production, Pi on production (heartbeat ONLINE), release APK on a phone over mobile data (Online; manual control answered "Mega link down", Mega not connected). Real relay run still to test
- [x] Flutter talks to the real API – ApiIrrigationService; verified on a real phone 2026-12-02 (dashboard, water zone, stop, Refill). actuators, thresholds and clear-alerts screens, Stop refill and the login fix built 2026-12-06 and tried on the phone against alpha.6 (reported OK)

## Week 3 – by Thu 2026-12-17
- [ ] Install on the bed, calibrate soil sensors (wet/dry cycles)
- [ ] Safety tests: Pi silent → Mega all OFF; low reservoir; sensor stale
- [ ] Installed by ~2026-12-14, then 48–72 h unattended soak test
- [ ] Per-device tokens; deploy 0.4.0 to production (backend side and tooling done on alpha 2026-12-06; no device uses a token yet; production still 0.3.2)
- [ ] Docs + demo script

## Buffer – 2026-12-18 → 12-20

## Fallbacks (decided in advance)
- BLE unreliable → ESP32 sends to the Pi over Wi-Fi.
- ~~MV1 (Tuya) unreliable → 12 V ball valve via a relay~~: MV1 removed from the design 2026-12-24.
- Flutter late → 3 screens only: live dashboard, manual control, alerts.
- Bed install late → bench-rig demo, bed as final step.

## Proposed sequence 2026-12-10 → 12-20 (proposal only, not yet confirmed by Mostafa; depends on the teammates' hardware)
_Status 2026-12-12 evening: the 10-11 Dec Pi bring-up is done except the Pi `.device_token`; the 12 Dec outputs step is half done (coils click, no loads; soak, mapping, master relay and E-stop still open); ESP32/BLE, MV1 and the flow meter not started._
- 10-11 Dec: Pi bring-up (README steps 1-10, `--bench`, pumps unpowered); Rayye ESP32 sketch + BLE test; ask teammates for their ready date, the 5 V coil supply and the 1-ch relay polarity.
- 12 Dec: outputs wired one at a time, 30-min dry soak; MV1 scan and hand test.
- 13 Dec: flow-meter bucket test; first real watering and refill from the phone (remove `--bench` first).
- 14 Dec: safety tests and demo rehearsal; bed install only if the hardware is ready, otherwise bench-rig demo.
- 15-17 Dec: 48-72 h soak, production deploy and per-device tokens, WALKTHROUGH update and demo script.
- 18-20 Dec: buffer.
