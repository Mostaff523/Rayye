# Rayye – Decisions

| Date | Decision | Why |
|---|---|---|
| 2026-11-29 | Own roadmap; the unfinished 26-Nov roadmap is dropped | It was incomplete |
| 2026-11-29 | **The Pi is the decision-maker** | Watering keeps working if the internet/cloud is down |
| 2026-11-29 | Cloud = config, history, alerts, command relay; cloud `tick()` becomes monitoring-only | One place decides – avoids two controllers fighting |
| 2026-11-29 | Commands reach the Pi by polling, with command IDs and ACKs | No inbound ports on the Pi; every command is confirmed |
| 2026-11-29 | Mega watchdog: all outputs OFF if the Pi goes silent; boot state is OFF | A crashed Pi must never leave water running |
| 2026-11-29 | Telemetry uploaded in batches; POSTs are never auto-retried | Retrying POSTs can create duplicates |
| 2026-11-29 | Per-device tokens (before production) | One leaked token shouldn't expose every device |
| 2026-11-29 | Backend verifies Firebase ID tokens instead of a static app token | A token baked into the app can be extracted |
| 2026-11-29 | Monorepo: app/, backend/, edge/, firmware/, docs/ | One place, one history, solo project |
| 2026-11-29 | Alpha runs isolated on the VM (port 8001, own volume and token) behind an SSH tunnel | Test without touching production |
| 2026-11-29 | HTTP client retries once on connect/read errors, idempotent methods only | Fixes the uvicorn 5 s keep-alive race without duplicate POSTs |
| 2026-11-30 | Repo docs (`docs/`) are the source of truth; one chat per workstream | Chat history gets lost; files don't |
| 2026-11-30 | Pi ↔ Mega serial protocol frozen as PROTO=1 (`docs/SERIAL_PROTOCOL.md`); the Pi refuses a Mega with another PROTO | `edge/main.py` can be built against a fixed contract |
| 2026-11-30 | Mega max-ON cap (30 min) latches: `SET x 1` is NAKed (`MAXON`) until the Pi sends `SET x 0` or `ALLOFF` | A Pi that re-sends its wanted state every second must not defeat the last-resort cap |
| 2026-11-30 | Relays assumed active-LOW until the bench test confirms (`config.h`) | Matches the optocoupled boards; floating inputs stay OFF |
| 2026-12-01 | **Safe shutdown order** on the Mega for `ALLOFF`, link watchdog and max-ON: P1 + P2 OFF first, wait 1 s (from the last pump stop), then SV1–SV4, then the master relay. Max-ON on any output shuts the whole system down this way. Non-blocking; `SET x 1` gets `NAK BUSY` meanwhile. Protocol → PROTO=2 | A pump must never push against closed valves (pressure spike, dead-heading). Closing only the capped valve under a running pump would do exactly that |
| 2026-11-30 | Edge start/stop order: source SV + zone SV ON, MV1 open → P1; stop P1 + P2 → 1 s → valves off → MV1 closed (1 s since 2026-12-01, matching the Mega's safe shutdown). P1 only runs into a confirmed-open path | Never pump against a closed valve |
| 2026-11-30 | Edge lockout (stored, manual reset) on no flow, Mega MAXON, MV1 failure, 3 Mega reboots/link losses in 10 min; plain stop on low tank / rain / sensor missing | Faults that need a human vs conditions that clear by themselves |
| 2026-11-30 | MV1 and cloud calls run off the control thread | A slow valve or HTTP call must never starve the 1 s Mega keep-alive |
| 2026-11-30 | Hydraulic layout confirmed: SV1 water tank / SV2 fert tank → P1 → MV1 → flow meter → SV3 Zone 1 / SV4 Zone 2; P2 refills the water tank (assumption) | Mostafa's build |
| 2026-11-30 | Hard interlocks live on the Pi (`edge/edge/interlocks.py`), checked before every SET and on every STATUS; breach → P1 off + lockout. The Mega does not enforce them (PROTO unchanged by this) | The Pi decides; the Mega only switches |
| 2026-11-30 | Undecided rules are explicit hooks in `edge/main.py` (`tank_empty`, `select_source`, `refill_wanted`) with safe placeholders; P2 never runs until its rule exists | Easy to fill in later, nothing unsafe meanwhile |
| 2026-12-01 | Cloud API v0.4 (`ARCHITECTURE.md`): commands expire (TTL 10–600 s, default 120 s); un-ACKed commands are re-delivered on every poll, so the Pi keeps the IDs it executed and only re-ACKs; ACK is idempotent | A stale "water now" must not run when the Pi reconnects; a lost ACK must not run a command twice |
| 2026-12-01 | Telemetry batches are deduplicated on the Pi's record id; the Pi re-sends unsynced rows on its next cycle (not an HTTP auto-retry) | Idempotent by design, so a resend after a lost reply creates no duplicates |
| 2026-12-01 | Firebase ID tokens verified with Google's public certs (PyJWT, no Admin SDK) plus a UID allowlist; empty list = no app user; the device token stays valid on app routes (admin) but Firebase users can't call device routes | Anyone can sign up in the app – only listed users may move water; no service-account key to manage |
| 2026-12-01 | Edge on PROTO=2: requires it; while the Mega reports STOPPING=1 the Pi sends no SETs and treats `NAK BUSY` as "wait", restoring wanted outputs once STOPPING=0; lockout and shutdown use ALLOFF so the Mega does the safe order | One shutdown order everywhere; no fighting the Mega's run-down |
| 2026-12-01 | Supabase removed; Firebase kept for Auth (and possibly FCM alerts later); backend is the only data store. App screens use the `IrrigationService` interface; `SimulatedIrrigationService` stays the default until the API implementation exists | Supabase was initialised but unused; one data store avoids two sources of truth; the interface lets the real API be swapped in without touching screens |
