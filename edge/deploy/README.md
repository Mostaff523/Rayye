# Run the edge controller as a systemd service on the Pi

| File (repo `edge/deploy/` = Pi `~/rayye/deploy/`) | What it is |
|---|---|
| `rayye-edge.service` | the edge controller (`python -m edge.service` → `edge.main --port …`), restarts on crash |
| `rayye-alpha-tunnel.service` | SSH tunnel to the alpha API on 127.0.0.1:8001 (replaces the tmux tunnel) – only for `RAYYE_CLOUD=alpha` |
| `edge.service.env.example` | settings: Mega port, cloud off/alpha, extra flags (`--sensors ble` …) – copy to `~/rayye/edge.service.env` |

`edge/edge/service.py` turns the env file into the `edge.main` command line, reads the alpha
token from `~/rayye/.alpha_token` itself (never in a unit file or a command), forces
`SIMULATION_MODE=true` (MV1 stays simulated unless `RAYYE_MV1=tuya`, see below) and refuses
`RAYYE_CLOUD=production` until production runs API v0.4 and knows `rayyeport`.

> **Lockouts survive restarts:** with a real Mega port a stored lockout (no flow, interlock
> breach, Mega reboot loop…) is kept across a crash-restart or a reboot – the journal shows
> `LOCKED OUT (kept from an earlier run)` and nothing waters until the cloud `reset_lockout`
> command or, by hand, `sudo systemctl stop rayye-edge` then one run with `--reset-lockout`
> (step 6 command + `RAYYE_ARGS=--reset-lockout` for that run only), then `start` again.
> **MV1 is simulated by default.** `RAYYE_MV1=tuya` in `edge.service.env` drives the real Tuya
> valve: id + local key come from `~/rayye/devices.json` (tinytuya wizard, Pi only, never copied
> into the repo or printed). Until the real valve has been tested by hand, run with no water in
> the pipes (bench / soak test).
> **No-flow (dry-pump) check is ON** with a real Mega port: on a dry bench the first pump run
> locks out ("no flow"). For a dry bench / soak test add `--bench` to `RAYYE_ARGS`, and
> **remove it before any water goes in**.
> **P2 auto refill is ON** (water tank ≤ 25 % → 90 %, max 300 s per refill, never during a
> zone run); add `--no-refill` to `RAYYE_ARGS` to keep P2 off on the bench.

## Install (all on the Pi unless stated)

1. **Copy the code** (on the laptop, from the repo root). Copies the package, tests and this
   folder into `~/rayye`; never touches `.env`, `.alpha_token` or `data/`.
   ```
   scp -r edge/edge edge/tests edge/deploy edge/requirements.txt mostaff523@<pi-ip>:~/rayye/
   ```
2. **Install the Python packages** into the venv. `requirements.txt` has everything the
   service needs: `pyserial` (real Mega), `bleak` (BLE sensors) and `tinytuya` (real MV1).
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
   Start with `RAYYE_CLOUD=off` and, while the pipes are dry, `RAYYE_ARGS=--bench`.
   ```
   cp ~/rayye/deploy/edge.service.env.example ~/rayye/edge.service.env
   nano ~/rayye/edge.service.env
   ```
6. **Dry run by hand** with exactly the service settings – shows the command it builds,
   then runs it in your terminal. Stop with Ctrl+C (safe shutdown runs).
   ```
   cd ~/rayye && set -a && . ./edge.service.env && set +a && .venv/bin/python -m edge.service
   ```
7. **Install the units** (copies them to systemd's folder and reloads systemd).
   ```
   sudo cp ~/rayye/deploy/rayye-edge.service ~/rayye/deploy/rayye-alpha-tunnel.service /etc/systemd/system/
   sudo systemctl daemon-reload
   ```
8. **Start it and watch the log.** The first line is `rayye-edge: python -m edge.main …`,
   then `Mega link up (FW=0.3.0 PROTO=2)` and a status line every 60 s.
   ```
   sudo systemctl start rayye-edge
   journalctl -u rayye-edge -f
   ```
9. **Check the stop path:** `stop` sends SIGTERM → the journal shows P1/P2 OFF, 1 s later
   valves OFF, MV1 closed, `Controller stopped`.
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
12. **Start on boot** – once steps 8–10 behave (a stored lockout is kept across reboots):
    `sudo systemctl enable rayye-edge`.

## Everyday commands
| Do | Command |
|---|---|
| status | `systemctl status rayye-edge` |
| live log / last hour | `journalctl -u rayye-edge -f` / `journalctl -u rayye-edge --since -1h` |
| change settings | edit `~/rayye/edge.service.env`, then `sudo systemctl restart rayye-edge` |
| BLE sensors | `RAYYE_ARGS=--sensors ble` |
| P2 auto refill off | add `--no-refill` to `RAYYE_ARGS` |
| dry bench test (no-flow check off) | add `--bench` to `RAYYE_ARGS`; remove it before water goes in |
| clear a lockout | cloud `reset_lockout` command, or stop + one hand run with `RAYYE_ARGS=--reset-lockout` |
| after copying new code | `sudo systemctl restart rayye-edge` |
| after editing a unit file | `sudo cp … /etc/systemd/system/ && sudo systemctl daemon-reload` |
| gave up after 5 crashes | fix the cause, `sudo systemctl reset-failed rayye-edge && sudo systemctl start rayye-edge` |

Exit code 2 (bad `edge.service.env`, bad flag, no bleak for `--sensors ble`) is not retried –
`journalctl -u rayye-edge -n 20` shows the reason.
