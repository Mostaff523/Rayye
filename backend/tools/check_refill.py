"""Recent commands, and P2 / events / water level for 90 s after the latest refill_tank.
Read-only. Run inside the alpha container, e.g. from PowerShell:
  Get-Content backend/tools/check_refill.py | ssh -i <key.pem> <user>@<vm> "sudo docker exec -i rayye-alpha python -"
"""
import sqlite3, json
db = sqlite3.connect('file:/data/rayye-alpha.db?mode=ro', uri=True)
D = 'rayyeport'
for r in db.execute("SELECT id,type,status,delivery_count,round(acked_at-created_at,1),result_detail FROM commands WHERE device_id=? ORDER BY id DESC LIMIT 5", (D,)).fetchall()[::-1]:
    print(r)
last = db.execute("SELECT id,created_at FROM commands WHERE device_id=? AND type='refill_tank' ORDER BY id DESC LIMIT 1", (D,)).fetchone()
if not last:
    raise SystemExit('no refill_tank command for ' + D)
cid, t0 = last
print('\n== since command %d (secs after queue, edge row, what)' % cid)
out = []
for rid, kind, at, p in db.execute("SELECT record_id,kind,at,payload FROM telemetry_records WHERE device_id=? AND at>=? AND at<=?", (D, t0, t0 + 90)):
    j = json.loads(p)
    if kind == 'actuator_state':
        w = '%s %s' % (j['actuator'], 'ON' if j['on'] else 'off')
    elif kind == 'event':
        w = 'EVENT[%s] %s' % (j['severity'], j['message'])
    elif kind == 'tank_level' and j['sensor_id'] == 'tank-water':
        w = 'tank-water %s%%' % j['value']
    else:
        continue
    out.append((int(rid.rsplit('-', 1)[1]), round(at - t0, 2), w))
for r in sorted(out):
    print(*r)
