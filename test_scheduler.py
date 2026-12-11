import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import run_daily_sync as runner

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'ledger.sqlite3'
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE proposals(decision_status TEXT, execution_status TEXT)')
        self.token = Path(self.tmp.name) / 'token'
        self.token.write_text('test-only-token')
        self.token.chmod(0o600)

    def test_calls_sync_with_same_ledger(self):
        with patch.object(runner, 'sync', return_value={'crm_writes':0}) as sync:
            runner.run(self.db, self.token)
            sync.assert_called_once_with('test-only-token', db_path=self.db.resolve(), preview=False)

    def test_preview_forwarded(self):
        with patch.object(runner, 'sync', return_value={'crm_writes':0}) as sync:
            runner.run(self.db, self.token, preview=True)
            sync.assert_called_once_with('test-only-token', db_path=self.db.resolve(), preview=True)

    def test_missing_ledger(self):
        with patch.object(runner, 'sync') as sync:
            with self.assertRaises(FileNotFoundError):
                runner.run(self.db.with_name('missing.sqlite3'), self.token)
            sync.assert_not_called()

    def test_missing_secret(self):
        with patch.dict(os.environ, {'BELLHAVEN_API_TOKEN':''}), patch.object(runner, 'sync') as sync:
            with self.assertRaises(ValueError):
                runner.run(self.db)
            sync.assert_not_called()

    def test_insecure_secret(self):
        self.token.chmod(0o644)
        with patch.object(runner, 'sync') as sync:
            with self.assertRaises(PermissionError):
                runner.run(self.db, self.token)
            sync.assert_not_called()

    def test_unresolved_approval(self):
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO proposals VALUES ('APPROVED','NOT_EXECUTED')")
        with patch.object(runner, 'sync') as sync:
            with self.assertRaises(RuntimeError):
                runner.run(self.db, self.token)
            sync.assert_not_called()

    def test_concurrent_sync(self):
        import fcntl
        with open(str(self.db.resolve())+'.sync.lock','a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(runner, 'sync') as sync:
                with self.assertRaises(RuntimeError):
                    runner.run(self.db,self.token)
                sync.assert_not_called()

if __name__ == '__main__':
    unittest.main()
