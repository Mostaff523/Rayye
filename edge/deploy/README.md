# Run the edge controller as a systemd service on the Pi

| File (repo `edge/deploy/` = Pi `~/rayye/deploy/`) | What it is |
|---|---|
| `rayye-edge.service` | the edge controller (`python -m edge.service` → `edge.main --port …`), restarts on crash |
| `rayye-alpha-tunnel.service` | SSH tunnel to the alpha API on 127.0.0.1:8001 (replaces the tmux tunnel) – only for `RAYYE_CLOUD=alpha` |
| `edge.service.env.example` | settings: Mega port, cloud off/alpha, extra flags (`--sensors ble` …) – copy to `~/rayye/edge.service.env` |

`edge/edge/service.py` turns the env file into the `edge.main` command line, reads the cloud
token itself (never in a unit file, a command or the journal – the journal only names the file):
`~/rayye/.device_token` (this Pi's own per-device token) when that file exists, else
`~/rayye/.alpha_token` (shared token, alpha only). It forces `SIMULATION_MODE=true`
and refuses `RAYYE_CLOUD=production` unless
`~/rayye/.device_token` exists **and** `RAYYE_PROD_URL` is set to an https URL (step 13).

> **Watering thresholds from the app:** with a cloud on, the edge reads `GET /devices/{id}/config`
> at start and every 60 s. Per zone, `low` = start an automatic run below this moisture %, `high` =
> stop it at/above this %. A bad config is rejected (journal + event) and the last good one stays;
> the last good one is kept in `data/edge.db`, so a restart without the cloud uses it (no config
> ever = built-in 30/45 %). Thresholds never change the safety rules (interlocks, no-flow, tank
> rules, max run time, lockouts) and commanded runs ignore them.

> **Lockouts survive restarts:** with a real Mega port a stored lockout (no flow, interlock
> breach, Mega reboot loop…) is kept across a crash-restart or a reboot – the journal shows
> `LOCKED OUT (kept from an earlier run)` and nothing waters until the cloud `reset_lockout`
> command or, by hand, `sudo systemctl stop rayye-edge` then one run with `--reset-lockout`
> (step 6 command + `RAYYE_ARGS="--reset-lockout"` for that run only), then `start` again.
> **MV1 was removed (2026-12-24):** it must sit unpowered in the OPEN position. Old `RAYYE_MV1*` /
> `RAYYE_TUYA_DEVICES` lines in `edge.service.env` are ignored (the journal names them) and can be
> deleted. A `--mv1…` or `--tuya-devices` flag inside `RAYYE_ARGS` must be deleted: it is now an
> unknown flag (exit code 2). A lockout stored for an MV1 failure is cleared like any other.
> **No-flow (dry-pump) check is ON** with a real Mega port: on a dry bench the first pump run
> locks out ("no flow"). For a dry bench / soak test add `--bench` to `RAYYE_ARGS`, and
> **remove it before any water goes in**.
> **P2 auto refill is ON** (water tank ≤ 20 % → 80 %, max 300 s per refill, never during a
> zone run). With a cloud on, the two levels come from the app through the same config as the watering
> thresholds, are kept in `data/edge.db`, and win over `data/ble_nodes.json`; nothing else about the
> refill changes. Add `--no-refill` to `RAYYE_ARGS` to keep P2 off on the bench.
> **Quote `RAYYE_ARGS` when it has more than one word:** `RAYYE_ARGS="--bench --no-refill"`.
> Unquoted, step 6 (bash) prints `--no-refill: command not found` and runs WITHOUT the flags
> (no-flow check ON, refill ON). systemd strips the double quotes too, so both read the same value.

## Install (all on the Pi unless stated)

1. **Copy the code** (on the laptop, from the repo root). Copies the package, tests and this
   folder into `~/rayye`; never touches `.env`, `.alpha_token` or `data/`.
   ```
   scp -r edge/edge edge/tests edge/deploy edge/requirements.txt mostaff523@<pi-ip>:~/rayye/
   ```
2. **Install the Python packages** into the venv. `requirements.txt` has everything the
   service needs: `pyserial` (real Mega) and `bleak` (BLE sensors).
   ```
   cd ~/rayye && source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. **Check the user's groups** – the service runs as `mostaff523` with its normal groups:
   `dialout` opens `/dev/ttyACM0`, `bluetooth` lets BlueZ scan.
   ```
   groups
   sudo usermod -aG dialout,bluetooth mostaff523     # only if one is missing, then log out/in
   ```
4. **Find a stable Mega port.** `/dev/ttyACM0` can become `ttyACM1` after a replug;
   the by-id path never changes.
   ```
   ls -l /dev/serial/by-id/
   ```
5. **Create the settings file** and set `RAYYE_PORT` to the by-id path (or keep `/dev/ttyACM0`).
   Start with `RAYYE_CLOUD=off` and, while the pipes are dry, `RAYYE_ARGS="--bench --no-refill"`
   (double quotes: the value has two words).
   ```
   cp ~/rayye/deploy/edge.service.env.example ~/rayye/edge.service.env
   nano ~/rayye/edge.service.env
   ```
6. **Dry run by hand** with exactly the service settings – shows the command it builds,
   then runs it in your terminal. Stop with Ctrl+C (safe shutdown runs). Check the printed
   command ends with your flags (e.g. `--bench --no-refill`); `command not found` above it means
   a value with spaces is missing its double quotes (step 5).
   ```
   cd ~/rayye && set -a && . ./edge.service.env && set +a && .venv/bin/python -m edge.service
   ```
7. **Install the units** (copies them to systemd's folder and reloads systemd).
   ```
   sudo cp ~/rayye/deploy/rayye-edge.service ~/rayye/deploy/rayye-alpha-tunnel.service /etc/systemd/system/
   sudo systemctl daemon-reload
   ```
8. **Start it and watch the log.** The first line is `rayye-edge: python -m edge.main …`,
   then `Mega link up (FW=0.4.0 PROTO=2)` (`FW=0.3.0` until the Mega is reflashed) and a status line every 60 s.
   ```
   sudo systemctl start rayye-edge
   journalctl -u rayye-edge -f
   ```
9. **Check the stop path:** `stop` sends SIGTERM → the journal shows P1/P2 OFF, 1 s later
   valves OFF, `Controller stopped`.
   ```
   sudo systemctl stop rayye-edge
   ```
10. **Check the crash path:** kill it hard. The Mega link watchdog must switch the relays
    OFF within ~3 s (pump first, valves +1 s); systemd restarts the service after 10 s.
    ```
    sudo systemctl start rayye-edge
    sudo systemctl kill -s SIGKILL rayye-edge
    journalctl -u rayye-edge -n 30
    ```
11. **Alpha cloud (optional):** stop the tmux tunnel first (port 8001 must be free), then
    start the tunnel service, set `RAYYE_CLOUD=alpha` in `edge.service.env`, restart the edge.
    ```
    sudo systemctl enable --now rayye-alpha-tunnel
    curl -s http://127.0.0.1:8001/health
    sudo systemctl restart rayye-edge
    ```
    **Per-device token (alpha.6):** this Pi's own token replaces the shared one without touching
    `.alpha_token`. Issue it on the VM (docs/RUNBOOK.md, "Deploy backend 0.4.0-alpha.6", B6) and copy
    it via the laptop as `~/rayye/.device_token.new` (the token never goes into a command), then on the Pi:
    ```
    cd ~/rayye && chmod 600 .device_token.new && mv .device_token.new .device_token
    ls -l .device_token          # -rw------- mostaff523 ...
    sudo systemctl restart rayye-edge
    journalctl -u rayye-edge -n 5   # first line ends "| token file: .device_token | ..."
    ```
    A 401 on the heartbeat = wrong file contents, a 403 = token of another device: `rm .device_token`
    and restart – the shared `.alpha_token` is used again. **One `.device_token` per cloud:** the alpha
    token and the production token are different; replace the file when switching `RAYYE_CLOUD`.
12. **Start on boot** – once steps 8–10 behave (a stored lockout is kept across reboots):
    `sudo systemctl enable rayye-edge`.
13. **Production (only after production runs 0.4.0-alpha.6 and has issued this Pi's token, RUNBOOK C7):**
    put the production token in `~/rayye/.device_token` (same `chmod 600` steps as above), then in
    `edge.service.env` set
    ```
    RAYYE_CLOUD=production
    RAYYE_PROD_URL=https://rayye-api.italynorth.cloudapp.azure.com
    ```
    and `sudo systemctl restart rayye-edge`. Without `.device_token`, or without an https
    `RAYYE_PROD_URL`, the service exits with code 2 and is not retried; the shared token is never
    sent to production. No tunnel is needed for production.

## Everyday commands
| Do | Command |
|---|---|
| status | `systemctl status rayye-edge` |
| live log / last hour | `journalctl -u rayye-edge -f` / `journalctl -u rayye-edge --since -1h` |
| change settings | edit `~/rayye/edge.service.env`, then `sudo systemctl restart rayye-edge` |
| BLE sensors | `RAYYE_ARGS="--sensors ble"` (quotes: more than one word) |
| P2 auto refill off | add `--no-refill` to `RAYYE_ARGS` |
| dry bench test (no-flow check off) | add `--bench` to `RAYYE_ARGS`; remove it before water goes in |
| clear a lockout | cloud `reset_lockout` command, or stop + one hand run with `RAYYE_ARGS="--reset-lockout"` |
| after copying new code | `sudo systemctl restart rayye-edge` |
| after editing a unit file | `sudo cp … /etc/systemd/system/ && sudo systemctl daemon-reload` |
| gave up after 5 crashes | fix the cause, `sudo systemctl reset-failed rayye-edge && sudo systemctl start rayye-edge` |

Exit code 2 (bad `edge.service.env`, bad flag, no bleak for `--sensors ble`) is not retried –
`journalctl -u rayye-edge -n 20` shows the reason.
