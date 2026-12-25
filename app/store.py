"""A tiny SQLite store for the page's "Recent activity" and the collector's own job history.

It lives in a directory the app can write to; when there is none (for example
a read-only install), it silently keeps everything in memory instead, and
``persistent`` tells the page so.
"""

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

from app.slurm.models import FinishedJob

logger = logging.getLogger(__name__)

KEEP_COMPLETIONS_S = 86400
KEEP_EVENTS = 50

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS completions (
    job_id TEXT PRIMARY KEY, state TEXT NOT NULL, exit_code TEXT NOT NULL,
    end REAL, user TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL,
    icon TEXT NOT NULL, text TEXT NOT NULL);
"""


@dataclass(frozen=True)
class Event:
    at: float
    kind: str  # good | warn | crit | info
    icon: str  # ok | x | alert | clock | server | link | disk
    text: str


def _open(directory: str | None) -> tuple[sqlite3.Connection, bool]:
    if directory:
        try:
            os.makedirs(directory, exist_ok=True)
            if os.access(directory, os.W_OK | os.X_OK):
                conn = sqlite3.connect(os.path.join(directory, "history.sqlite3"), check_same_thread=False)
                conn.executescript(_SCHEMA)
                return conn, True
        except (OSError, sqlite3.Error) as exc:
            logger.warning("history store %s not usable (%s); keeping history in memory", directory, exc)
        else:
            logger.warning("history store %s is not writable; keeping history in memory", directory)
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.executescript(_SCHEMA)
    return conn, False


class HistoryStore:
    def __init__(self, directory: str | None):
        self._lock = threading.Lock()
        self._conn, self.persistent = _open(directory)
        try:
            self.since = self._init_since()
        except sqlite3.Error as exc:  # e.g. read-only file or full disk: keep the page up
            logger.warning("history store %s not writable (%s); keeping history in memory", directory, exc)
            self._conn, self.persistent = _open(None)
            self.since = self._init_since()

    def _init_since(self) -> float:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO meta VALUES ('since', ?)", (repr(time.time()),))
            return float(self._conn.execute("SELECT value FROM meta WHERE key='since'").fetchone()[0])

    def record_completions(self, items: Iterable[FinishedJob]) -> list[FinishedJob]:
        """Store ended jobs once each; returns the ones not seen before."""
        new = []
        with self._lock, self._conn:
            for f in items:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO completions VALUES (?, ?, ?, ?, ?, ?)",
                    (f.job_id, f.state, f.exit_code, f.end, f.user, f.name),
                )
                if cur.rowcount:
                    new.append(f)
        return new

    def completions_since(self, ts: float) -> list[FinishedJob]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id, state, exit_code, end, user, name FROM completions WHERE end >= ? ORDER BY end",
                (ts,),
            ).fetchall()
        return [FinishedJob(*row) for row in rows]

    def record_event(self, e: Event) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT INTO events (at, kind, icon, text) VALUES (?, ?, ?, ?)",
                               (e.at, e.kind, e.icon, e.text))

    def recent_events(self, limit: int = KEEP_EVENTS) -> list[Event]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, kind, icon, text FROM events ORDER BY at DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Event(*row) for row in rows]

    def prune(self, now: float) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM completions WHERE end < ?", (now - KEEP_COMPLETIONS_S,))
            self._conn.execute(
                "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY at DESC, id DESC LIMIT ?)",
                (KEEP_EVENTS,),
            )
