import hashlib
import hmac
import os
from pathlib import Path
import sqlite3
import time
import uuid


class BusyLicence(RuntimeError):
    pass


class Store:
    """Local-machine lock and redacted run history. No raw licence/profile persistence."""
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        secret_path = directory / 'lock.key'
        try:
            fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as file:
                file.write(os.urandom(32))
        except FileExistsError:
            pass
        for _ in range(20):
            self.secret = secret_path.read_bytes()
            if len(self.secret) == 32:
                break
            time.sleep(0.05)
        else:
            raise OSError('Local lock key is incomplete')
        self.db = sqlite3.connect(directory / 'runs.sqlite3', timeout=10)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, candidate_id TEXT, status TEXT, started REAL, updated REAL);
          CREATE TABLE IF NOT EXISTS locks(licence_key TEXT PRIMARY KEY, run_id TEXT UNIQUE, updated REAL);
          CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,run_id TEXT,status TEXT,message TEXT,at REAL);
        ''')
        self.db.commit()

    def acquire(self, candidate):
        key = hmac.new(self.secret, candidate.licence_number.get_secret_value().upper().encode(), hashlib.sha256).hexdigest()
        run_id, now = str(uuid.uuid4()), time.time()
        try:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('INSERT INTO locks VALUES(?,?,?)', (key, run_id, now))
            self.db.execute('INSERT INTO runs VALUES(?,?,?,?,?)', (run_id, candidate.candidate_id, 'OPENING', now, now))
            self.db.commit()
        except sqlite3.IntegrityError:
            self.db.rollback()
            raise BusyLicence('This licence already has a local run. Close its browser before explicitly unlocking a stale run.') from None
        return run_id

    def event(self, run_id, status, message):
        now = time.time()
        self.db.execute('UPDATE runs SET status=?,updated=? WHERE id=?', (status, now, run_id))
        self.db.execute('UPDATE locks SET updated=? WHERE run_id=?', (now, run_id))
        self.db.execute('INSERT INTO events(run_id,status,message,at) VALUES(?,?,?,?)', (run_id, status, message, now))
        self.db.commit()

    def release(self, run_id):
        self.db.execute('DELETE FROM locks WHERE run_id=?', (run_id,))
        self.db.commit()

    def unlock(self, run_id):
        self.event(run_id, 'MANUALLY_UNLOCKED', 'Local owner explicitly cleared the stale lock.')
        self.release(run_id)

    def history(self, run_id):
        return [dict(status=row[0], message=row[1], at=row[2]) for row in self.db.execute('SELECT status,message,at FROM events WHERE run_id=? ORDER BY id', (run_id,))]

    def close(self):
        self.db.close()
