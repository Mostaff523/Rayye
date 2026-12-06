"""Issue, rotate, revoke or list per-device tokens (docs/ARCHITECTURE.md, "Cloud API v0.4" -> "Auth").

Works directly on the backend SQLite file (default: $RAYYE_DB), so run it where the DB is - on the VM that
means inside the container (see docs/RUNBOOK.md, "Per-device tokens"). The DB keeps only a SHA-256 hash.

The new token is written ONCE to the --out file (created new, mode 0600; an existing file is never
overwritten). It is never printed, logged or passed on the command line.

  python tools/issue_device_token.py issue  --device rayyeport --out /tmp/rayyeport.token
  python tools/issue_device_token.py issue  --device rayyeport --out /tmp/rayyeport.token --rotate
  python tools/issue_device_token.py revoke --device rayyeport
  python tools/issue_device_token.py list
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # backend/ (or /app in the container)
from app import device_tokens  # noqa: E402  (stdlib-only module, no FastAPI import)


def open_db(path):
    if not path:
        sys.exit('No database: pass --db or set RAYYE_DB')
    if not Path(path).is_file():
        sys.exit(f'Database not found: {path} (start the API once so it creates the tables)')
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    device_tokens.init_table(db)
    return db


def write_new_file(path, text):
    """Create the file exclusively with mode 0600 (the umask can only remove bits)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text + '\n')


def when(t):
    return '-' if t is None else datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def cmd_issue(db, args):
    out = Path(args.out)
    if out.exists():
        sys.exit(f'{out} already exists; choose a new path (an existing file is never overwritten)')
    if not out.parent.is_dir():
        sys.exit(f'Folder {out.parent} does not exist')
    try:
        with db:   # one transaction: the hash is stored only if the file could be written
            token = device_tokens.issue(db, args.device, rotate=args.rotate)
            write_new_file(out, token)
    except ValueError as error:
        sys.exit(str(error))
    except OSError as error:
        sys.exit(f'Could not write {out}: {error.strerror} (nothing stored)')
    print(f'Token for {args.device} written to {out} (mode 0600). '
          f'{"The old token stopped working. " if args.rotate else ""}Move it to the device, then delete this copy.')


def cmd_revoke(db, args):
    with db:
        changed = device_tokens.revoke(db, args.device)
    print(f'Token for {args.device} revoked.' if changed else f'{args.device} has no active token.')


def cmd_list(db, _args):
    rows = device_tokens.listing(db)
    if not rows:
        print('No per-device tokens.')
    for r in rows:
        state = 'revoked ' + when(r['revoked_at']) if r['revoked_at'] else 'active'
        print(f"{r['device_id']:<20} {state:<32} issued {when(r['created_at'])}   last used {when(r['last_used_at'])}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--db', default=os.environ.get('RAYYE_DB', ''), help='SQLite file (default: $RAYYE_DB)')
    sub = p.add_subparsers(dest='action', required=True)
    i = sub.add_parser('issue', help='new token for a registered device, written to --out')
    i.add_argument('--device', required=True)
    i.add_argument('--out', required=True, help='new file to write the token to (must not exist)')
    i.add_argument('--rotate', action='store_true', help='replace an active token (the old one stops working)')
    r = sub.add_parser('revoke', help='stop a device token working')
    r.add_argument('--device', required=True)
    sub.add_parser('list', help='devices with tokens (no secrets shown)')
    args = p.parse_args(argv)
    db = open_db(args.db)
    try:
        {'issue': cmd_issue, 'revoke': cmd_revoke, 'list': cmd_list}[args.action](db, args)
    finally:
        db.close()


if __name__ == '__main__':
    main()
