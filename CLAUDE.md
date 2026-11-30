# Start here (read first in every Rayye chat)

Rayye Smart Irrigation – mechatronics graduation project, solo (Mostafa), funder check-in
every Thursday, whole system due ~2026-12-20.

## Rules for every chat
- Read `docs/STATUS.md` first, then the docs your workstream needs.
- The Pi is the decision-maker; cloud = config, history, alerts, command relay. See `DECISIONS.md`.
- Give numbered step-by-step guides that explain what each step does and why.
- Never ask Mostafa to type tokens or keys into commands; load them from files.
- Never read, copy or commit `.pem`, `.alpha_token`, `.env`, `*.db`.
- At the end of a chat: update `STATUS.md` (and `PLAN.md` / `DECISIONS.md` if they changed).

## Which docs per workstream
| Chat | Read | Work in |
|---|---|---|
| Planning | STATUS, PLAN | docs/ |
| Firmware | HARDWARE, ARCHITECTURE, SERIAL_PROTOCOL | firmware/ |
| Edge | STATUS, ARCHITECTURE, HARDWARE, SERIAL_PROTOCOL | edge/ |
| Backend & deploy | STATUS, RUNBOOK | backend/ |
| App | STATUS, ARCHITECTURE | app/ |
| Debug: X | RUNBOOK | wherever the bug is |
