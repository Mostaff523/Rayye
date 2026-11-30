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
| 2026-11-30 | Edge start/stop order: MV1 open → zone SV → pump; stop pump → 2 s → SV off → MV1 closed. Pump only runs into a confirmed-open path | Never pump against a closed valve |
| 2026-11-30 | Edge lockout (stored, manual reset) on no flow, Mega MAXON, MV1 failure, 3 Mega reboots/link losses in 10 min; plain stop on low tank / rain / sensor missing | Faults that need a human vs conditions that clear by themselves |
| 2026-11-30 | MV1 and cloud calls run off the control thread | A slow valve or HTTP call must never starve the 1 s Mega keep-alive |
