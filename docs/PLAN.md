# Rayye – 3-week plan (2026-11-29 → ~2026-12-20)

Funder check-in every **Thursday**. _Ticked 2026-12-01 13:15._ Fallbacks are listed at the bottom.

## Week 1 – by Thu 2026-12-03
- [x] Alpha backend deployed in isolation, Pi heartbeat through tunnel
- [x] Repo restructure (app/, backend/, edge/, firmware/, docs/)
- [x] Edge code copied into `edge/`
- [x] Backend auto-watering → monitoring-only (0.4.0-alpha.3, not yet deployed)
- [x] `edge/main.py` decision-maker – simulation, PROTO=2, interlocks, 26/26 checks (PR #3)
- [ ] systemd unit + run on the Pi against the real Mega
- [x] Mega firmware 0.3.0: protocol, ACKs, boot-safe OFF, watchdog, safe shutdown order – compiled, host tests (PR #2, #4)
- [ ] Mega LED bench test on the real board (needs relay active-LOW test)

## Week 2 – by Thu 2026-12-10
- [ ] ESP32 soil nodes (BLE) + Pi BLE receiver
- [ ] Relays wired to SV1–SV4, pumps, MV1; manual test of each output
- [x] Backend v0.4 (alpha.4, PR #5): actuators, command queue with ACK, telemetry batches from the Pi,
      Firebase ID-token verification – merged, NOT yet deployed to the alpha container
- [x] Edge cloud client for v0.4: command poller + telemetry uploader (PR #7, offline tests only)
- [x] Flutter groundwork: Supabase/unused deps removed, service interface (PR #6)
- [ ] Flutter talks to the real API (dashboard, manual control, alerts) – ApiIrrigationService

## Week 3 – by Thu 2026-12-17
- [ ] Install on the bed, calibrate soil sensors (wet/dry cycles)
- [ ] Safety tests: Pi silent → Mega all OFF; low reservoir; sensor stale
- [ ] Installed by ~2026-12-14, then 48–72 h unattended soak test
- [ ] Per-device tokens; deploy 0.4.0 to production
- [ ] Docs + demo script

## Buffer – 2026-12-18 → 12-20

## Fallbacks (decided in advance)
- BLE unreliable → ESP32 sends to the Pi over Wi-Fi.
- MV1 (Tuya) unreliable → plain 12 V motorised ball valve via a relay.
- Flutter late → 3 screens only: live dashboard, manual control, alerts.
- Bed install late → bench-rig demo, bed as final step.
