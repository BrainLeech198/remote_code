"""Single-worker encrypted Windows audit archive for the LAN desktop."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import threading
import time

from .audit import Journal
from ..core.lan import protect


class DesktopJournal(Journal):
    def __init__(self, path, capacity=2000):
        super().__init__(capacity)
        self.path = path
        self.days, self.megabytes = 7, 16
        self.warning = ""
        self.generation = 0
        self.order = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audit")
        self.slots = threading.BoundedSemaphore(4096)
        self.submit(self.load, self.generation)

    def submit(self, fn, *args):
        if not self.slots.acquire(False):
            self.warn()
            return

        def work():
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(self.path)) as db, db:
                    fn(db, *args)
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                self.warn()
            finally:
                self.slots.release()
        try:
            self.pool.submit(work)
        except RuntimeError:
            self.slots.release()
            self.warn()

    def warn(self):
        with self.lock:
            self.warning = "部分历史记录无法保存或读取"
            self.revision += 1

    def load(self, db, generation):
        db.execute("PRAGMA auto_vacuum=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS events (ts REAL, body BLOB)")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON events(ts)")
        db.execute("CREATE TABLE IF NOT EXISTS prefs (days INTEGER, mb INTEGER)")
        settings = db.execute("SELECT days, mb FROM prefs").fetchone()
        if settings:
            self.days, self.megabytes = settings
        self.trim(db)
        saved = OrderedDict()
        for body, in db.execute("SELECT body FROM events ORDER BY rowid DESC LIMIT ?", (self.capacity,)):
            try:
                row = json.loads(protect(body, decrypt=True))
                saved[row["id"]] = row
            except (OSError, ValueError, KeyError, TypeError):
                self.warn()
        with self.lock:
            if self.generation != generation:
                return
            current = OrderedDict(reversed(saved.items()))
            current.update(self.rows)
            while len(current) > self.capacity:
                current.popitem(last=False)
            self.rows = current
            self.revision += 1

    def trim(self, db):
        db.execute("DELETE FROM events WHERE ts < ?", (time.time() - self.days * 86400,))
        pages = self.megabytes * 1024**2 // db.execute("PRAGMA page_size").fetchone()[0]
        while db.execute("PRAGMA page_count").fetchone()[0] - db.execute(
                "PRAGMA freelist_count").fetchone()[0] > pages:
            if not db.execute("DELETE FROM events WHERE rowid IN "
                              "(SELECT rowid FROM events ORDER BY rowid LIMIT 32)").rowcount:
                break

    def configure(self, days, mb):
        if not 1 <= days <= 365 or not 1 <= mb <= 512:
            raise ValueError()

        def update(db):
            db.execute("DELETE FROM prefs")
            db.execute("INSERT INTO prefs VALUES (?,?)", (days, mb))
            self.days, self.megabytes = days, mb
            self.trim(db)
            with self.lock:
                cutoff = time.time() - days * 86400
                self.rows = OrderedDict((k, v) for k, v in self.rows.items()
                                        if not v["finished"] or v["received"] >= cutoff)
                self.revision += 1
        self.submit(update)

    def clear(self):
        with self.order:
            with self.lock:
                self.generation += 1
                self.rows = OrderedDict((k, v) for k, v in self.rows.items() if not v["finished"])
                self.revision += 1
            self.submit(lambda db: db.execute("DELETE FROM events"))

    def change(self, ident, state, **fields):
        with self.order:
            super().change(ident, state, **fields)
            if fields.get("finished"):
                with self.lock:
                    row = self.rows.get(ident)
                if row:
                    self.submit(self.save, dict(row))

    def save(self, db, row):
        blob = protect(json.dumps(row, ensure_ascii=False).encode())
        db.execute("INSERT INTO events VALUES (?,?)", (row["received"], blob))
        self.trim(db)

    def close(self):
        self.pool.shutdown()
