"""Import plant / soil knowledge for the ADVISORY recommendation engine from a CSV or JSON file.

Format and units: backend/knowledge_base/README.md. Templates: backend/knowledge_base/templates/.

  python tools/import_knowledge_base.py --kind soils --file my_soils.csv --dry-run     # check only
  python tools/import_knowledge_base.py --kind soils --file my_soils.csv               # write
  python tools/import_knowledge_base.py --file plant_stages.json                       # JSON may carry "kind"

Rules:
- Every row needs a `source`; a row without one is rejected.
- A row is stored as `validated` only when it has `validated_by` AND `validated_at` (the expert's name and the date
  they validated it); otherwise it is stored as `draft`. The engine ignores drafts.
- Template rows (a value starting with EXAMPLE, or a <placeholder>) are refused.
- All or nothing: if any row has an error, nothing is written (exit 1).
- Units and ranges are checked (volumetric water content is a fraction m3/m3, e.g. 0.30, not 30).

Works on the SQLite file (default $RAYYE_DB), like issue_device_token.py; run it where the DB is. It only writes
the kb_* tables (and adds a missing plant / soil name to the catalog). It never changes zones, thresholds or commands.
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # backend/ (or /app in the container)
from app import kb  # noqa: E402  (stdlib-only module, no FastAPI import)


def read_rows(path, kind):
    """-> (kind, [row dicts]). CSV: header row, one kind per file. JSON: a list, or {"kind": ..., "rows": [...]}."""
    p = Path(path)
    text = p.read_text(encoding='utf-8-sig')
    if p.suffix.lower() == '.json':
        data = json.loads(text)
        if isinstance(data, dict):
            file_kind = data.get('kind')
            if kind and file_kind and kind != file_kind:
                raise SystemExit(f'--kind {kind} but the file says kind {file_kind}')
            kind = kind or file_kind
            data = data.get('rows')
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise SystemExit('JSON must be a list of objects or {"kind": ..., "rows": [objects]}')
        rows = data
    elif p.suffix.lower() == '.csv':
        reader = csv.DictReader(text.splitlines())
        if reader.fieldnames is None:
            raise SystemExit('CSV has no header row')
        rows = [{k.strip(): v for k, v in r.items() if k is not None} for r in reader]
        rows = [r for r in rows if any((v or '').strip() for v in r.values())]   # skip blank lines
    else:
        raise SystemExit('file must end in .csv or .json')
    if kind not in kb.KINDS:
        raise SystemExit(f'--kind must be one of {", ".join(kb.KINDS)}')
    return kind, rows


def check(kind, rows):
    """-> (clean rows, errors as 'row N: message'). Row numbers are 1-based data rows (CSV: line N+1)."""
    clean, errors = [], []
    for i, row in enumerate(rows, 1):
        try:
            clean.append(kb.validate_row(kind, row))
        except kb.RowError as e:
            errors.append(f'row {i}: {e}')
    return clean, errors


def run(argv=None, out=print):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--file', required=True, help='CSV or JSON file')
    ap.add_argument('--kind', choices=tuple(kb.KINDS), help='plant_stages | fertigation | soils | sensor_calibrations')
    ap.add_argument('--db', default=os.getenv('RAYYE_DB', ''), help='SQLite file (default $RAYYE_DB)')
    ap.add_argument('--dry-run', action='store_true', help='validate only, write nothing')
    args = ap.parse_args(argv)

    kind, rows = read_rows(args.file, args.kind)
    if not rows:
        out('No data rows.')
        return 1
    clean, errors = check(kind, rows)
    for e in errors:
        out(f'ERROR {e}')
    if errors:
        out(f'{len(errors)} of {len(rows)} row(s) rejected - nothing written.')
        return 1
    drafts = sum(r['status'] == 'draft' for r in clean)
    out(f'{len(clean)} row(s) valid ({len(clean) - drafts} validated, {drafts} draft).')
    if args.dry_run:
        out('Dry run: nothing written.')
        return 0
    if not args.db:
        out('No database: pass --db or set RAYYE_DB')
        return 2
    if not Path(args.db).is_file():
        out(f'Database not found: {args.db} (start the API once so it creates the tables)')
        return 2
    db = sqlite3.connect(args.db, timeout=10)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        with db:   # one transaction
            kb.init_tables(db)
            for action, label in kb.write_rows(db, kind, clean, imported_from=Path(args.file).name):
                out(f'{action:8} {label}')
    finally:
        db.close()
    if drafts:
        out('Drafts are ignored by the recommendation engine until imported again with validated_by + validated_at.')
    return 0


if __name__ == '__main__':
    sys.exit(run())
