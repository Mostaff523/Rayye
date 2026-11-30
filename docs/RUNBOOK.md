# Rayye – Runbook

Secrets never go in this file or in commands you type: the alpha token lives in
`~/rayye/.alpha_token` on the Pi (chmod 600); the VM key is `rayye.backend_key.pem` on the laptop.

## Connect
- **Laptop → VM:** `ssh -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" Mostaff@172.213.8.181`
- **Laptop → Pi:** `ssh mostaff523@<pi-ip>` (IP changes per network)
- **Pi → alpha tunnel** (run in tmux):
  `ssh -N -i ~/.ssh/rayye_vm_tunnel -L 8001:127.0.0.1:8001 Mostaff@172.213.8.181`
  The tunnel key is restricted to port-forwarding 127.0.0.1:8001 only.

## VM (all docker commands need sudo)
- Containers: `rayye-api` = production (0.3.2), `rayye-alpha` = alpha (port 8001).
- Status: `sudo docker ps`
- Alpha health: `curl -s http://127.0.0.1:8001/health`
- Start alpha (first time):
  `sudo docker run -d --name rayye-alpha --restart unless-stopped -p 127.0.0.1:8001:8000 -v rayye-alpha-data:/data -e RAYYE_DB=/data/rayye-alpha.db -e RAYYE_API_TOKEN="$ALPHA_TOKEN" -e RAYYE_DEPLOYMENT_TARGET=alpha-test rayye-api:0.4.0-alpha.2`
- From alpha.4 also pass `-e RAYYE_FIREBASE_PROJECT_ID=rayye-4de2f -e RAYYE_FIREBASE_ALLOWED_UIDS="$(cat ~/rayye-alpha.uids)"`
  (one line of comma-separated Firebase UIDs in that file). Without the UID list the app gets 403 – by design.
- Backend tests: `PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider`

## Pi
- Always first: `cd ~/rayye && source .venv/bin/activate`
- Load alpha token: `ALPHA_TOKEN=$(tr -d '[:space:]' < ~/rayye/.alpha_token)`
- Heartbeat diagnostics: `python -m tests.check_heartbeat`
- Alpha heartbeat run (tunnel must be up):
  `API_BASE_URL=http://127.0.0.1:8001 API_TOKEN="$ALPHA_TOKEN" SIMULATION_MODE=true python -m tests.run_alpha_heartbeat`
- Do **not** edit `~/rayye/.env` for alpha runs – it points at production.

## Common failures
| Symptom | Cause | Fix |
|---|---|---|
| `Connection reset by peer` through tunnel | alpha container stopped | `sudo docker start rayye-alpha` |
| `permission denied ... docker.sock` | not in docker group | prefix `sudo` |
| `ModuleNotFoundError: tests` on Pi | wrong dir / no venv | `cd ~/rayye && source .venv/bin/activate` |
| `HTTP None` after idle | keep-alive race | fixed by the retry adapter in `api_client.py` |
| pytest "import file mismatch" | nested copy from double unzip | remove it + `__pycache__` + `.pytest_cache` |
