# Start here (read first in every Rayye chat)

Rayye Smart Irrigation – mechatronics graduation project, solo (Mostafa), funder check-in
every Thursday, whole system due ~2026-12-20.

## Rules for every chat
- Read `docs/STATUS.md` first, then the docs your workstream needs.
- The Pi is the decision-maker; cloud = config, history, alerts, command relay. See `DECISIONS.md`.
- Give numbered step-by-step guides that explain what each step does and why.
- Never ask Mostafa to type tokens or keys into commands; load them from files.
- Never read, copy or commit `.pem`, `.alpha_token`, `.env`, `*.db`.
- Mostafa wants to stay ahead of schedule: when a task is done, propose the next unblocked item from `PLAN.md` (pulling later-week work forward) instead of stopping.
- At the end of a chat: update `STATUS.md` (left uncommitted for Mostafa) (and `PLAN.md` / `DECISIONS.md` if they changed).

## Git: Mostafa commits and pushes
- Never run `git commit`, `git push`, `git merge`, `git rebase` or `gh pr` commands, and never open or merge PRs.
- Work in the main checkout (no worktrees). Create a new branch when a change needs one and say which; leave all changes uncommitted.
- At the end of a task, list the changed files and suggest a commit message; Mostafa reviews, commits and pushes.

## Which docs per workstream
| Chat | Read | Work in |
|---|---|---|
| Planning | STATUS, PLAN | docs/ |
| Firmware | HARDWARE, ARCHITECTURE, SERIAL_PROTOCOL | firmware/ |
| Edge | STATUS, ARCHITECTURE, HARDWARE, SERIAL_PROTOCOL | edge/ |
| Backend & deploy | STATUS, RUNBOOK | backend/ |
| App | STATUS, ARCHITECTURE | app/ |
| Debug: X | RUNBOOK | wherever the bug is |
