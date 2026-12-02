"""Actuator registry (enabled, state), pending commands and rayyeport last_seen.
Read-only. Run inside the alpha container, e.g. from PowerShell:
  Get-Content backend/tools/check_p2.py | ssh -i <key.pem> <user>@<vm> "sudo docker exec -i rayye-alpha python -"
"""
import sqlite3, time
db = sqlite3.connect('file:/data/rayye-alpha.db?mode=ro', uri=True)
print('actuators (id, enabled, state):', db.execute('SELECT id,enabled,state FROM actuators ORDER BY rowid').fetchall())
print('pending commands:', db.execute("SELECT id,type,status FROM commands WHERE status IN ('queued','delivered') AND expires_at>?", (time.time(),)).fetchall())
r = db.execute("SELECT round(?-last_seen,0) FROM devices WHERE id='rayyeport'", (time.time(),)).fetchone()
print('rayyeport last_seen age s:', r and r[0])
