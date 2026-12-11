"""Persistent, read-only daily reconciliation runner for macOS/Linux cron."""
import argparse
import fcntl
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from bellhaven_daily_sync import sync


def run(db, token_file=None, preview=False):
    db = Path(db).expanduser().resolve()
    if not db.is_file():
        raise FileNotFoundError('Persistent ledger is missing; restore or initialize it explicitly.')
    token = os.environ.get('BELLHAVEN_API_TOKEN', '').strip()
    if token_file is not None:
        token_file = Path(token_file).expanduser()
        if stat.S_IMODE(token_file.stat().st_mode) & 0o077:
            raise PermissionError('Token file must be private (chmod 600).')
        token = token_file.read_text(encoding='utf-8').strip()
    if not token:
        raise ValueError('Supply BELLHAVEN_API_TOKEN or a private --token-file.')
    with open(str(db) + '.sync.lock', 'a', encoding='utf-8') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another scheduled sync is already running.') from None
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=30)) as con:
            if con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise RuntimeError('Ledger integrity check failed.')
            blocked = con.execute("SELECT COUNT(*) FROM proposals WHERE execution_status IN ('IN_PROGRESS','PARTIAL','UNCERTAIN','FAILED') OR (decision_status='APPROVED' AND execution_status='NOT_EXECUTED')").fetchone()[0]
            if blocked:
                raise RuntimeError('Resolve unfinished approved or uncertain executions before sync.')
        # The module also rechecks unresolved execution state within the write transaction.
        result = sync(token, db_path=db, preview=preview)
        if result['crm_writes'] != 0:
            raise RuntimeError('Unexpected CRM write reported.')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--token-file', type=Path)
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    print('Sync started:', datetime.now(timezone.utc).isoformat(), flush=True)
    try:
        result = run(args.db, args.token_file, args.preview)
        # Keep routine logs limited to counts, not underlying CRM records.
        print(json.dumps({k:v for k,v in result.items() if k != 'proposals'}, indent=2))
    except Exception as exc:
        # Do not log arbitrary exception content, which could contain sensitive source data.
        print('Sync failed:', type(exc).__name__, file=sys.stderr)
        return 1
    print('Sync finished:', datetime.now(timezone.utc).isoformat(), flush=True)
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
