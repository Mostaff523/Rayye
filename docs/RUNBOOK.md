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

## Deploy backend 0.4.0-alpha.8 (alpha first, then production)

What changes: the read-only weather routes `GET /weather` (app) and `GET /devices/{id}/weather` (Pi). Contract: ARCHITECTURE
"Weather forecast". No DB change, no new Python package, no API key, no new required setting. It changes no watering.

New needs:
- **Outbound HTTPS from the container** to `api.open-meteo.com` and `archive-api.open-meteo.com` (step B3 checks it).
- **Optional** location settings, only if the bed is not in Port Said. Add them to the env file, without quotes:
  `RAYYE_WEATHER_NAME`, `RAYYE_WEATHER_LATITUDE` + `RAYYE_WEATHER_LONGITUDE` (always both), `RAYYE_WEATHER_TIMEZONE`.
  Absent or empty = Port Said, 31.265, 32.302, Africa/Cairo. An invalid value only turns the weather routes into 503;
  the log says `Weather disabled: ...` and everything else keeps running.

Same rules as before: no token is ever typed or printed.

### A. Build (laptop, after committing)
1. Run the tests: in `backend/`, `python -m pytest tests -q -p no:cacheprovider` -> **177 passed**.
   *Why:* never ship an image whose tests you have not seen pass. (They fake Open-Meteo, so they also pass offline.)
2. Pack only committed files, from the repo root in PowerShell:
   `git archive --format=tar -o "$env:TEMP\rayye-backend-alpha8.tar" HEAD backend`
3. Copy it to the VM:
   `scp -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" "$env:TEMP\rayye-backend-alpha8.tar" Mostaff@172.213.8.181:~/`
4. On the VM:
   `mkdir -p ~/rayye-build-alpha8 && tar -xf ~/rayye-backend-alpha8.tar -C ~/rayye-build-alpha8`
   `cd ~/rayye-build-alpha8/backend && sudo docker build -t rayye-api:0.4.0-alpha.8 .`

### B. Alpha (`rayye-alpha`, 127.0.0.1:8001)
1. Save the current settings, values hidden:
   `(umask 077; sudo docker inspect rayye-alpha --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^RAYYE_' > ~/rayye-alpha.env)`
   *Why:* the new container must get exactly the same token, DB path and UID list. No DB backup is needed for the schema
   (nothing changes); take one as in alpha.7 step B2 if you want it anyway.
2. Swap containers, keeping the old one stopped for rollback:
   `sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha7`
   `sudo docker run -d --name rayye-alpha --restart unless-stopped -p 127.0.0.1:8001:8000 -v rayye-alpha-data:/data --env-file ~/rayye-alpha.env rayye-api:0.4.0-alpha.8`
   `curl -s http://127.0.0.1:8001/health` -> `"version":"0.4.0-alpha.8"`
3. Ask for the forecast from inside the container (the shared token is used there and never shown):
   `sudo docker exec rayye-alpha python -c "import os,urllib.request as u; print(u.urlopen(u.Request('http://127.0.0.1:8000/weather',headers={'Authorization':'Bearer '+os.environ['RAYYE_API_TOKEN']}),timeout=20).read().decode())"`
   -> JSON with `"stale":false` and 3 days, today first. If `usual_max_c` is null, run it again after a minute (the 10-year values
   are fetched in the background). *Why:* this proves the VM can reach both Open-Meteo hosts.
4. If it fails: `HTTP Error 503` = Open-Meteo not reached or wrong settings, see
   `sudo docker logs --tail 30 rayye-alpha | grep -i -E "open-meteo|weather"`. A 404 = the old image is still running.

**Alpha rollback:** `sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha8-bad && sudo docker rename rayye-alpha-alpha7 rayye-alpha && sudo docker start rayye-alpha`

### C. Production (`rayye-api`, 127.0.0.1:8000), after alpha is fine
1. Check that the mount and port still match the command in step 2 (no values printed):
   `sudo docker inspect rayye-api --format '{{.Config.Image}} {{range .Mounts}}{{.Source}}->{{.Destination}} {{end}}{{json .HostConfig.PortBindings}}'`
   -> `rayye-api:0.4.0-alpha.7 /srv/rayye-data->/data` and host `127.0.0.1` port `8000`. **Stop if it differs.**
2. Same as B1 and B2 for production:
   `(umask 077; sudo docker inspect rayye-api --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^RAYYE_' > ~/rayye-prod.env)`
   `sudo docker stop rayye-api && sudo docker rename rayye-api rayye-api-alpha7`
   `sudo docker run -d --name rayye-api --restart unless-stopped -p 127.0.0.1:8000:8000 -v /srv/rayye-data:/data --env-file ~/rayye-prod.env rayye-api:0.4.0-alpha.8`
3. Check `/health` (`curl -s https://rayye-api.italynorth.cloudapp.azure.com/health` -> `0.4.0-alpha.8`), then run B3 with `rayye-api`.

**Production rollback:** `sudo docker stop rayye-api && sudo docker rename rayye-api rayye-api-alpha8-bad && sudo docker rename rayye-api-alpha7 rayye-api && sudo docker start rayye-api`

## Deploy backend 0.4.0-alpha.7 (alpha only)

What changes: the read-only advisory route `GET /zones/{id}/recommendation`, and the knowledge-base import tool
`tools/import_knowledge_base.py` (now in the image). Contract: ARCHITECTURE "Recommendation (advisory, read-only)".
DB changes are additive only: 4 new, **empty** tables (`kb_plant_stages`, `kb_fertigation`, `kb_soils`,
`kb_sensor_calibrations`) created on start. Nothing is seeded and no existing table or column changes.
The Pi and the app need no change: the new route only reads, and nothing the Pi reads (`/devices/{id}/config`) changes.
Production stays on its current version: take alpha.7 there later with section C of the alpha.6 guide, using the alpha.7 image.

Same rules as alpha.6: no token is ever typed or printed; env values are copied from the running container into a `chmod 600` file.

### A. Build (laptop, after committing)
1. Run the tests: in `backend/`, `python -m pytest tests -q -p no:cacheprovider` → **135 passed**.
   *Why:* never ship an image whose tests you have not seen pass.
2. Pack only committed files (no `.env`, no `*.db` can slip in), from the repo root in PowerShell:
   `git archive --format=tar -o "$env:TEMP\rayye-backend-alpha7.tar" HEAD backend`
   *Why:* `git archive` takes `HEAD`, so uncommitted work is not shipped. Commit first.
3. Copy it to the VM:
   `scp -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" "$env:TEMP\rayye-backend-alpha7.tar" Mostaff@172.213.8.181:~/`
4. On the VM (`ssh -i … Mostaff@172.213.8.181`):
   `mkdir -p ~/rayye-build-alpha7 && tar -xf ~/rayye-backend-alpha7.tar -C ~/rayye-build-alpha7`
   `cd ~/rayye-build-alpha7/backend && sudo docker build -t rayye-api:0.4.0-alpha.7 .`
   *Why:* the same pattern as before. The alpha.6 image stays on the VM for rollback.

### B. Alpha (`rayye-alpha`, 127.0.0.1:8001)
1. Save the current settings again, values hidden (the alpha.6 file may be stale or deleted):
   `(umask 077; sudo docker inspect rayye-alpha --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^RAYYE_' > ~/rayye-alpha.env)`
   Check the names only: `cut -d= -f1 ~/rayye-alpha.env` → `RAYYE_DB`, `RAYYE_API_TOKEN`, `RAYYE_DEPLOYMENT_TARGET`,
   `RAYYE_FIREBASE_PROJECT_ID`, `RAYYE_FIREBASE_ALLOWED_UIDS`.
   *Why:* the new container must get exactly the same token, DB path and UID list without anyone typing them.
2. Back up the DB (a consistent copy while it runs):
   `sudo docker exec rayye-alpha python -c "import os,sqlite3; s=sqlite3.connect(os.environ['RAYYE_DB']); d=sqlite3.connect('/data/backup-before-alpha7.db'); s.backup(d); d.close(); print('backup ok')"`
   → `backup ok`.
3. **Before** the swap, note what must not change (laptop, tunnel up, fresh ID token from `python backend/tools/get_firebase_id_token.py`), PowerShell:
   `$t = (Get-Content "$env:USERPROFILE\.rayye\firebase_id_token" -Raw).Trim()`
   `curl.exe -s -H "Authorization: Bearer $t" http://127.0.0.1:8001/zones/1/thresholds`
   `curl.exe -s -H "Authorization: Bearer $t" "http://127.0.0.1:8001/commands?limit=3"`
   Keep both outputs. *Why:* step 7 proves the new route changed neither thresholds nor the command queue on the real alpha DB.
4. Swap containers, keeping the old one stopped for rollback:
   `sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha6`
   `sudo docker run -d --name rayye-alpha --restart unless-stopped -p 127.0.0.1:8001:8000 -v rayye-alpha-data:/data --env-file ~/rayye-alpha.env rayye-api:0.4.0-alpha.7`
   *Why:* the edge loses alpha for a few seconds only; it keeps watering offline and re-sends its telemetry later.
5. Check the service: `curl -s http://127.0.0.1:8001/health` → `"version":"0.4.0-alpha.7"`;
   `sudo docker logs --tail 20 rayye-alpha` shows no traceback.
6. Check the new tables exist and are **empty** (read-only query):
   `sudo docker exec rayye-alpha python -c "import os,sqlite3; d=sqlite3.connect(os.environ['RAYYE_DB']); print([(t, d.execute('SELECT COUNT(*) FROM '+t).fetchone()[0]) for t in ('kb_plant_stages','kb_fertigation','kb_soils','kb_sensor_calibrations')])"`
   → all four with `0`. *Why:* proves the migration ran and nothing was seeded.
7. The new route, from the laptop (same `$t`; get a new token if an hour has passed):
   `curl.exe -s -H "Authorization: Bearer $t" http://127.0.0.1:8001/zones/1/recommendation`
   → JSON with `"advisory_only":true`, `"validated_data_available":false`, `"recommended":null` and `missing` naming the
   absent plant / soil. `comparison.effective` and `forecast.to_effective_low` use the real alpha readings (from the laptop edge
   if it has run recently; otherwise `no_current_reading` / `not_enough_data`, which is correct).
   Then re-run the two step-3 commands: the output must be the **same** (the thresholds' `updated_at` is unchanged and there are no new commands).
   A 404 here means the old image is still running (check `/health`).
8. Check the import tool is in the image and refuses a template (dry run, writes nothing):
   `sudo docker cp ~/rayye-build-alpha7/backend/knowledge_base/templates/soils.csv rayye-alpha:/tmp/soils.csv`
   `sudo docker exec rayye-alpha python tools/import_knowledge_base.py --kind soils --file /tmp/soils.csv --dry-run; echo "exit $?"`
   → `ERROR row 1: EXAMPLE / placeholder row …`, `nothing written.`, `exit 1`.
   `sudo docker exec -u 0 rayye-alpha rm /tmp/soils.csv`
9. Edge: nothing to do. Its heartbeat `last_seen` keeps moving (`GET /devices`) and the config poller logs no new version
   (the config is unchanged).
10. When everything has run for a day: `sudo docker rm rayye-alpha-alpha6`. Delete `/data/backup-before-alpha7.db` later.

**Alpha rollback** (alpha.6 ignores the new empty tables):
`sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha7-bad && sudo docker rename rayye-alpha-alpha6 rayye-alpha && sudo docker start rayye-alpha`
then `curl -s http://127.0.0.1:8001/health` → `0.4.0-alpha.6`. The Pi's token works on both (no auth change in alpha.7).
Only if the DB itself is damaged: stop the container and restore `/data/backup-before-alpha7.db` over the file named by `RAYYE_DB`.

### C. Import expert knowledge (later, when validated values arrive)
Format and units: `backend/knowledge_base/README.md`. One file per kind. Rows with `validated_by` + `validated_at` become
`validated`; rows without them are stored as drafts, which the engine ignores. This changes no threshold and no command.
1. On the laptop, run the tool against a throw-away DB first (start the API locally once so `rayye.db` exists):
   `python tools/import_knowledge_base.py --kind soils --file <expert file>.csv --db rayye.db --dry-run`
   Fix every `ERROR row N` until it says `… valid`.
2. Copy the file to the VM (`scp -i … <file> Mostaff@172.213.8.181:~/`), then into the container:
   `sudo docker cp ~/<file>.csv rayye-alpha:/tmp/kb.csv`
3. Back up the DB (B2 with the name `backup-before-kb-import.db`). Then run a dry run, and the real import if it passes:
   `sudo docker exec rayye-alpha python tools/import_knowledge_base.py --kind soils --file /tmp/kb.csv --dry-run`
   `sudo docker exec rayye-alpha python tools/import_knowledge_base.py --kind soils --file /tmp/kb.csv`
   (`--db` is not needed: the container's `RAYYE_DB` is used.) Then remove the copy: `sudo docker exec -u 0 rayye-alpha rm /tmp/kb.csv`.
4. Check: `GET /zones/1/recommendation?plant_id=<id>&stage=<stage>&soil_id=<id>` (ids from `GET /plants`, `GET /soils`) →
   `validated_data_available:true` once a validated plant stage **and** a validated soil exist; `source_rows` lists them.
   Applying a recommendation is a separate decision: `PUT /zones/{id}/thresholds` from the app.

## Deploy backend 0.4.0-alpha.6 (alpha first, then production)

What changes: alerts routes (filters, unread count, clear all), `GET/PUT /zones/{id}/thresholds`, Pi config
`GET /devices/{id}/config`, per-device tokens (table `device_tokens`, tool `tools/issue_device_token.py` now in the image).
The shared `RAYYE_API_TOKEN` keeps working, so the Pi and the laptop edge need no change on day one.
DB changes are additive only (new table + 2 new `zones` columns, created on start).

Rules for every step: no token is ever typed or printed. Env values are copied from the running container into a
`chmod 600` file; device tokens go from the tool straight into a file.

### A. Build (laptop, after committing)
1. Run the tests: in `backend/`, `python -m pytest tests -q -p no:cacheprovider` → 103 passed.
   *Why:* never ship an image whose tests you have not seen pass.
2. Pack only committed files (no `.env`, no `*.db` can slip in), from the repo root in PowerShell:
   `git archive --format=tar -o "$env:TEMP\rayye-backend-alpha6.tar" HEAD backend`
3. Copy it to the VM:
   `scp -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" "$env:TEMP\rayye-backend-alpha6.tar" Mostaff@172.213.8.181:~/`
4. On the VM (`ssh -i … Mostaff@172.213.8.181`):
   `mkdir -p ~/rayye-build-alpha6 && tar -xf ~/rayye-backend-alpha6.tar -C ~/rayye-build-alpha6`
   `cd ~/rayye-build-alpha6/backend && sudo docker build -t rayye-api:0.4.0-alpha.6 .`
   *Why:* same pattern as alpha.4/.5; the old images stay on the VM for rollback.

### B. Alpha (`rayye-alpha`, 127.0.0.1:8001)
1. Save the current settings, values hidden (one-time file, readable only by you):
   `(umask 077; sudo docker inspect rayye-alpha --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^RAYYE_' > ~/rayye-alpha.env)`
   Check the names only: `cut -d= -f1 ~/rayye-alpha.env` → expect `RAYYE_DB`, `RAYYE_API_TOKEN`, `RAYYE_DEPLOYMENT_TARGET`,
   `RAYYE_FIREBASE_PROJECT_ID`, `RAYYE_FIREBASE_ALLOWED_UIDS`.
   *Why:* the new container must get exactly the same token, DB path and UID list without anyone typing them.
2. Back up the DB (consistent copy while it runs):
   `sudo docker exec rayye-alpha python -c "import os,sqlite3; s=sqlite3.connect(os.environ['RAYYE_DB']); d=sqlite3.connect('/data/backup-before-alpha6.db'); s.backup(d); d.close(); print('backup ok')"`
3. Swap containers, keeping the old one stopped for rollback:
   `sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha5`
   `sudo docker run -d --name rayye-alpha --restart unless-stopped -p 127.0.0.1:8001:8000 -v rayye-alpha-data:/data --env-file ~/rayye-alpha.env rayye-api:0.4.0-alpha.6`
4. Check: `curl -s http://127.0.0.1:8001/health` → `"version":"0.4.0-alpha.6"`; `sudo docker logs --tail 20 rayye-alpha` shows no traceback.
5. App-route check from the laptop (tunnel `ssh -N -i … -L 8001:127.0.0.1:8001 Mostaff@172.213.8.181` up, fresh ID token from
   `python backend/tools/get_firebase_id_token.py`), PowerShell:
   `$t = (Get-Content "$env:USERPROFILE\.rayye\firebase_id_token" -Raw).Trim()`
   `curl.exe -s -H "Authorization: Bearer $t" http://127.0.0.1:8001/notifications/unread-count`
   `curl.exe -s -H "Authorization: Bearer $t" http://127.0.0.1:8001/zones/1/thresholds`
   → JSON, not 401/403. The edge still runs on the shared token: its heartbeat `last_seen` keeps moving (`GET /devices`).
6. Issue the Pi's own token on alpha (written to a file in the container, copied out, then removed there):
   `sudo docker exec rayye-alpha python tools/issue_device_token.py issue --device rayyeport --out /tmp/rayyeport.token`
   `(umask 077; sudo docker cp rayye-alpha:/tmp/rayyeport.token ~/rayyeport.alpha.token) && sudo docker exec rayye-alpha rm /tmp/rayyeport.token`
   `sudo chown "$USER": ~/rayyeport.alpha.token && chmod 600 ~/rayyeport.alpha.token`
   `sudo docker exec rayye-alpha python tools/issue_device_token.py list` → `rayyeport  active …`
7. Move it to the Pi via the laptop (the tunnel key cannot copy files):
   laptop: `scp -i "D:\Me\Uni\Senior Project\rayye.backend_key.pem" Mostaff@172.213.8.181:~/rayyeport.alpha.token "$env:USERPROFILE\.rayye\"`
   laptop: `scp "$env:USERPROFILE\.rayye\rayyeport.alpha.token" mostaff523@<pi-ip>:~/rayye/.alpha_token.new`
   Pi: `cd ~/rayye && chmod 600 .alpha_token.new && mv .alpha_token .alpha_token.shared && mv .alpha_token.new .alpha_token`
   Then delete the copies: VM `rm ~/rayyeport.alpha.token`, laptop `Remove-Item "$env:USERPROFILE\.rayye\rayyeport.alpha.token"`.
   *Why:* `edge.service` and the alpha commands above already read `~/rayye/.alpha_token` and send `Authorization: Bearer`;
   swapping the file contents is the whole edge change. Keep `.alpha_token.shared` until step 8 passes.
8. Restart the edge (`sudo systemctl restart rayye-edge` or rerun the alpha command) and check: heartbeat 200, commands still
   arrive. In the VM: `sudo docker exec rayye-alpha python tools/issue_device_token.py list` → `last used` is recent.
   A 401 on heartbeat = wrong file contents; a 403 = token of another device. Fix: put `.alpha_token.shared` back.
9. When everything has run for a day: `sudo docker rm rayye-alpha-alpha5`, delete `/data/backup-before-alpha6.db` later.

**Alpha rollback** (DB changes are additive, alpha.5 runs on the new DB unchanged):
`sudo docker stop rayye-alpha && sudo docker rename rayye-alpha rayye-alpha-alpha6-bad && sudo docker rename rayye-alpha-alpha5 rayye-alpha && sudo docker start rayye-alpha`
then `curl -s http://127.0.0.1:8001/health` → `0.4.0-alpha.5`. On the Pi put `.alpha_token.shared` back as `.alpha_token`
(alpha.5 knows no per-device tokens). Only if the DB itself is damaged: stop the container and restore
`/data/backup-before-alpha6.db` over the file named by `RAYYE_DB` (e.g. with a throw-away `docker run --rm -v rayye-alpha-data:/data …`).

### C. Production (`rayye-api`, still 0.3.2) – only after alpha has run clean
Production jumps 0.3.2 → 0.4.0-alpha.6, so it also gets everything from alpha.2–.5 (actuators, command queue, telemetry
batches, Firebase auth). The DB migration is additive, but take the backup seriously.
1. Look before touching (no values printed):
   `sudo docker inspect rayye-api --format '{{.Config.Image}} {{range .Mounts}}{{.Name}}{{.Source}}->{{.Destination}} {{end}}{{json .HostConfig.PortBindings}}'`
   `sudo docker inspect rayye-api --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1`
   `sudo docker exec rayye-api printenv RAYYE_DB`
   Write down image, volume, port binding and `RAYYE_DB`. **Stop here if `RAYYE_DB` is not on a mounted volume** – the data
   would vanish with the container; ask in a backend chat first.
2. Save settings and back up the DB (same as B1–B2, names changed):
   `(umask 077; sudo docker inspect rayye-api --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^RAYYE_' > ~/rayye-prod.env)`
   `sudo docker exec rayye-api python -c "import os,sqlite3; s=sqlite3.connect(os.environ['RAYYE_DB']); d=sqlite3.connect(os.path.join(os.path.dirname(os.environ['RAYYE_DB']) or '.','backup-before-0.4.db')); s.backup(d); d.close(); print('backup ok')"`
3. Add the Firebase settings production does not have yet (0.3.2 had no Firebase auth; without the UID list the app gets 403,
   by design): append them to the env file from the files you already use for alpha, values not shown:
   `grep -E '^RAYYE_FIREBASE_(PROJECT_ID|ALLOWED_UIDS)=' ~/rayye-alpha.env >> ~/rayye-prod.env`
   Check the names: `cut -d= -f1 ~/rayye-prod.env` (each name once; `RAYYE_DEPLOYMENT_TARGET` should not say alpha).
4. Swap containers with the same port and volume you wrote down in step 1:
   `sudo docker stop rayye-api && sudo docker rename rayye-api rayye-api-0.3.2`
   `sudo docker run -d --name rayye-api --restart unless-stopped -p <same port binding> -v <same volume>:<same path> --env-file ~/rayye-prod.env rayye-api:0.4.0-alpha.6`
5. Check: `curl -s https://rayye-api.italynorth.cloudapp.azure.com/health` → `0.4.0-alpha.6`;
   `sudo docker logs --tail 30 rayye-api` clean. The Pi's production heartbeat (its `.env`, shared token) keeps working.
6. Register `rayyeport` on production (shared token used inside the container, never shown):
   `sudo docker exec rayye-api python -c "import os,json,urllib.request as u; r=u.Request('http://127.0.0.1:8000/devices', data=json.dumps({'id':'rayyeport','kind':'raspberry-pi','transport':'wifi'}).encode(), method='POST', headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['RAYYE_API_TOKEN']}); print(u.urlopen(r).status)"`
   → `201` (`HTTP Error 409` = already registered, fine). *Why:* commands, telemetry batches and config only work for a
   registered `raspberry-pi`.
7. Production device token: same as B6 with `rayye-api` and `--out /tmp/rayyeport.token`, saved as `~/rayyeport.prod.token`.
   Do **not** move it into the Pi's `.env` yet: the edge launcher still refuses `RAYYE_CLOUD=production` (edge change needed
   first, see STATUS). Keep it `chmod 600` on the VM or revoke it (`… issue_device_token.py revoke --device rayyeport`).

**Production rollback:** `sudo docker stop rayye-api && sudo docker rename rayye-api rayye-api-0.4-bad && sudo docker rename rayye-api-0.3.2 rayye-api && sudo docker start rayye-api`
→ `/health` says 0.3.2. 0.3.2 ignores the new tables/columns. If anything looks wrong with the data, stop the container
and copy `backup-before-0.4.db` back over the `RAYYE_DB` file (throw-away container on the same volume) before starting 0.3.2.
