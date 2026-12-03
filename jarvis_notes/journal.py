"""SQLite journal: every incoming message is stored here before anything else happens."""
import sqlite3
import threading
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, external_id TEXT NOT NULL, received_at TEXT NOT NULL,
  raw TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', path TEXT, reply TEXT, kind TEXT,
  UNIQUE(source, external_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Journal:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.executescript(SCHEMA)
            if "section" not in {row["name"] for row in self.db.execute("PRAGMA table_info(messages)")}:
                self.db.execute("ALTER TABLE messages ADD COLUMN section TEXT")  # where a trashed note came from

    def close(self):
        self.db.close()

    def add(self, source: str, external_id: str, raw: str, now: datetime):
        """Return (row, is_new). A repeated delivery returns the first row."""
        with self.lock, self.db:
            cursor = self.db.execute("INSERT OR IGNORE INTO messages(source,external_id,received_at,raw) "
                                     "VALUES(?,?,?,?)", (source, external_id, now.isoformat(timespec="seconds"), raw))
            new = cursor.rowcount == 1
        return self.db.execute("SELECT * FROM messages WHERE source=? AND external_id=?",
                               (source, external_id)).fetchone(), new

    def get(self, message_id: int):
        with self.lock:
            return self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()

    def update(self, message_id: int, **fields):
        names = ",".join(f"{name}=?" for name in fields)
        with self.lock, self.db:
            self.db.execute(f"UPDATE messages SET {names} WHERE id=?", (*fields.values(), message_id))

    def with_status(self, *statuses, limit: int = 20):
        marks = ",".join("?" * len(statuses))
        with self.lock:
            return self.db.execute(f"SELECT * FROM messages WHERE status IN ({marks}) ORDER BY id LIMIT ?",
                                   (*statuses, limit)).fetchall()

    def notes(self):
        with self.lock:
            return self.db.execute("SELECT id,path,section FROM messages WHERE kind='note' AND path IS NOT NULL "
                                   "ORDER BY id DESC").fetchall()

    def after(self, message_id: int, limit: int = 20):
        with self.lock:
            return self.db.execute("SELECT * FROM messages WHERE id>? ORDER BY id LIMIT ?",
                                   (message_id, limit)).fetchall()

    def last_id(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]

    def recent(self, after: int, limit: int):
        """Finished messages of every channel for a shared feed, oldest first."""
        with self.lock:
            rows = self.db.execute("SELECT id,source,raw,reply,kind,received_at FROM messages WHERE id>? AND reply "
                                   "IS NOT NULL ORDER BY id DESC LIMIT ?", (after, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def recent_dialog(self, before_id: int, since: datetime, limit: int = 4):
        """The shared history: turns from every channel, oldest first."""
        with self.lock:
            rows = self.db.execute("SELECT id,raw,reply,source,kind FROM messages WHERE id<? AND reply IS NOT NULL AND "
                                   "received_at>=? ORDER BY id DESC LIMIT ?",
                                   (before_id, since.isoformat(timespec="seconds"), limit)).fetchall()
        return list(reversed(rows))

    def setting(self, key: str, default: str = "") -> str:
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def save_setting(self, key: str, value: str):
        with self.lock, self.db:
            self.db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, value))
