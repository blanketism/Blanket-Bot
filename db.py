"""creates a database, row per post and report"""

import datetime as dt
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id        INTEGER PRIMARY KEY,
    book      TEXT NOT NULL,
    exercise  TEXT NOT NULL,
    thread_id INTEGER NOT NULL,
    UNIQUE (book, exercise)
);
CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY,
    post_id       INTEGER NOT NULL REFERENCES posts (id),
    message_id    INTEGER NOT NULL,
    kind          TEXT NOT NULL,                            -- typo, logic, alternative
    details       TEXT NOT NULL,
    reporter_id   INTEGER NOT NULL,
    reporter_name TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open',             -- open, resolved, rejected
    created_at    TEXT NOT NULL
);
"""

@dataclass
class Report:
    id: int
    post_id: int
    message_id: int
    kind: str
    details: str
    reporter_id: int
    reporter_name: str
    status: str
    created_at: str


class Database:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def thread_id(self, book: str, exercise: str) -> int | None:
        row = self.conn.execute(
            "SELECT thread_id FROM posts WHERE book = ? AND exercise = ?", (book, exercise)
        ).fetchone()
        return row["thread_id"] if row else None

    def reports(self, book: str, exercise: str) -> list[Report]:
        rows = self.conn.execute(
            "SELECT reports.* FROM reports JOIN posts ON posts.id = reports.post_id"
            " WHERE book = ? AND exercise = ? ORDER BY reports.id",
            (book, exercise),
        )
        return [Report(**row) for row in rows]

    def add_report(
        self,
        *,
        book: str,
        exercise: str,
        thread_id: int,
        message_id: int,
        kind: str,
        details: str,
        reporter_id: int,
        reporter_name: str,
    ) -> int:
        """Save a report, and its post if the exercise is new. Returns the report's id."""
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self.conn:
            # A deleted post is replaced by a new one, so the thread can change.
            self.conn.execute(
                "INSERT INTO posts (book, exercise, thread_id) VALUES (?, ?, ?)"
                " ON CONFLICT (book, exercise) DO UPDATE SET thread_id = excluded.thread_id",
                (book, exercise, thread_id),
            )
            cursor = self.conn.execute(
                "INSERT INTO reports"
                " (post_id, message_id, kind, details, reporter_id, reporter_name, created_at)"
                " SELECT id, ?, ?, ?, ?, ?, ? FROM posts WHERE book = ? AND exercise = ?",
                (message_id, kind, details, reporter_id, reporter_name, now, book, exercise),
            )
        assert cursor.lastrowid is not None  # always set after an insert
        return cursor.lastrowid
