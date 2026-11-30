# Rayye – 3-week plan (2026-11-29 → ~2026-12-20)

Funder check-in every **Thursday**. Fallbacks are listed at the bottom.

## Week 1 – by Thu 2026-12-03
- [x] Alpha backend deployed in isolation, Pi heartbeat through tunnel
- [x] Repo restructure (app/, backend/, edge/, firmware/, docs/)
- [ ] Edge code copied into `edge/`
- [x] Backend auto-watering → monitoring-only (0.4.0-alpha.3, not yet deployed)
- [ ] `edge/main.py` decision-maker service + systemd unit
- [ ] Mega firmware: serial protocol, ACKs, boot-safe OFF, watchdog; bench test with LEDs

## Week 2 – by Thu 2026-12-10
- [ ] ESP32 soil nodes (BLE) + Pi BLE receiver
- [ ] Relays wired to SV1–SV4, pumps, MV1; manual test of each output
- [ ] Backend v0.4: actuators, command queue with ACK, telemetry batches from the Pi,
      Firebase ID-token verification
- [ ] Flutter talks to the real API (dashboard, manual control, alerts)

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
