"""The database: one row per post, report and edit."""

import datetime as dt
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id        INTEGER PRIMARY KEY,
    book      TEXT NOT NULL,
    exercise  TEXT NOT NULL,
    thread_id INTEGER NOT NULL,                             -- 0 if it only has deleted reports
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
    status        TEXT NOT NULL DEFAULT 'open',             -- open, accepted, rejected, deleted
    created_at    TEXT NOT NULL,
    note          TEXT NOT NULL DEFAULT '',                 -- the reviewer's note
    ready         INTEGER NOT NULL DEFAULT 1,               -- 0 while it's still being written
    todo_id       INTEGER,                                  -- its message in the to-do channel
    reviewer_id   INTEGER,                                  -- who gave the result
    reviewer_name TEXT NOT NULL DEFAULT '',
    log_id        INTEGER                                   -- its message in the log channel
);
CREATE TABLE IF NOT EXISTS edits (
    id           INTEGER PRIMARY KEY,
    report_id    INTEGER NOT NULL REFERENCES reports (id),
    old_book     TEXT NOT NULL,
    old_exercise TEXT NOT NULL,
    old_kind     TEXT NOT NULL,
    old_details  TEXT NOT NULL,
    editor_id    INTEGER NOT NULL,
    edited_at    TEXT NOT NULL
);
"""

# Columns added later, for databases that don't have them yet.
NEW_COLUMNS = {
    "note": "TEXT NOT NULL DEFAULT ''",
    "ready": "INTEGER NOT NULL DEFAULT 1",
    "todo_id": "INTEGER",
    "reviewer_id": "INTEGER",
    "reviewer_name": "TEXT NOT NULL DEFAULT ''",
    "log_id": "INTEGER",
}


@dataclass
class Post:
    id: int
    book: str
    exercise: str
    thread_id: int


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
    note: str
    ready: bool  # 0 or 1 in the database
    todo_id: int | None
    reviewer_id: int | None
    reviewer_name: str
    log_id: int | None


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        existing = {row["name"] for row in self.conn.execute("PRAGMA table_info(reports)")}
        for name, definition in NEW_COLUMNS.items():
            if name not in existing:
                self.conn.execute(f"ALTER TABLE reports ADD COLUMN {name} {definition}")

    def close(self) -> None:
        self.conn.close()

    def copy(self) -> bytes:
        """The whole database, as the contents of a .db file."""
        return self.conn.serialize()

    def thread_id(self, book: str, exercise: str) -> int | None:
        row = self.conn.execute(
            "SELECT thread_id FROM posts WHERE book = ? AND exercise = ?", (book, exercise)
        ).fetchone()
        return row["thread_id"] or None if row else None

    def reports(self, book: str, exercise: str) -> list[Report]:
        rows = self.conn.execute(
            "SELECT reports.* FROM reports JOIN posts ON posts.id = reports.post_id"
            " WHERE book = ? AND exercise = ? AND status != 'deleted' ORDER BY reports.id",
            (book, exercise),
        )
        return [Report(**row) for row in rows]

    def find_post(self, post_id: int) -> Post | None:
        row = self.conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return Post(**row) if row else None

    def post(self, post_id: int) -> Post:
        """A report's post, which always exists."""
        post = self.find_post(post_id)
        assert post is not None
        return post

    def report(self, report_id: int) -> Report | None:
        row = self.conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        return Report(**row) if row else None

    def report_at(self, message_id: int) -> Report | None:
        row = self.conn.execute(
            "SELECT * FROM reports WHERE message_id = ?", (message_id,)
        ).fetchone()
        return Report(**row) if row else None

    def all_reports(self) -> list[Report]:
        rows = self.conn.execute("SELECT * FROM reports WHERE status != 'deleted' ORDER BY id")
        return [Report(**row) for row in rows]

    def report_listed_at(self, todo_id: int) -> Report | None:
        """The report whose to-do entry is this message."""
        row = self.conn.execute("SELECT * FROM reports WHERE todo_id = ?", (todo_id,)).fetchone()
        return Report(**row) if row else None

    def todo_reports(self) -> list[Report]:
        """Reports that belong in the to-do channel, or are still listed there."""
        rows = self.conn.execute(
            "SELECT * FROM reports WHERE status = 'open' OR todo_id IS NOT NULL ORDER BY id"
        )
        return [Report(**row) for row in rows]

    def log_reports(self) -> list[Report]:
        """Reports that belong in the log channel, or are still listed there."""
        rows = self.conn.execute(
            "SELECT * FROM reports WHERE status IN ('accepted', 'rejected')"
            " OR log_id IS NOT NULL ORDER BY id"
        )
        return [Report(**row) for row in rows]

    def buttons_version(self) -> int:
        """The version of the buttons on every report. See update_buttons."""
        return self.conn.execute("PRAGMA user_version").fetchone()[0]

    def set_buttons_version(self, version: int) -> None:
        self.conn.execute(f"PRAGMA user_version = {version:d}")

    def save_post(self, book: str, exercise: str, thread_id: int) -> int:
        """Save an exercise's post, or update it if there is one. Returns the post's id."""
        # The thread only changes if the old post was deleted by hand, and its reports with it.
        self.conn.execute(
            "UPDATE reports SET status = 'deleted' WHERE post_id ="
            " (SELECT id FROM posts WHERE book = ? AND exercise = ? AND thread_id != ?)",
            (book, exercise, thread_id),
        )
        rows = self.conn.execute(
            "INSERT INTO posts (book, exercise, thread_id) VALUES (?, ?, ?)"
            " ON CONFLICT (book, exercise) DO UPDATE SET thread_id = excluded.thread_id"
            " RETURNING id",
            (book, exercise, thread_id),
        ).fetchall()
        return rows[0]["id"]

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
        ready: bool,
    ) -> int:
        """Save a report, and its post if the exercise is new. Returns the report's id."""
        with self.conn:
            post_id = self.save_post(book, exercise, thread_id)
            cursor = self.conn.execute(
                "INSERT INTO reports"
                " (post_id, message_id, kind, details, reporter_id, reporter_name, ready,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (post_id, message_id, kind, details, reporter_id, reporter_name, ready, now()),
            )
        assert cursor.lastrowid is not None  # always set after an insert
        return cursor.lastrowid

    def edit_report(self, report_id: int, *, kind: str, details: str, editor_id: int) -> None:
        """Change a report, keeping the old version in edits."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO edits"
                " (report_id, old_book, old_exercise, old_kind, old_details, editor_id, edited_at)"
                " SELECT reports.id, book, exercise, kind, details, ?, ?"
                " FROM reports JOIN posts ON posts.id = reports.post_id WHERE reports.id = ?",
                (editor_id, now(), report_id),
            )
            self.conn.execute(
                "UPDATE reports SET kind = ?, details = ? WHERE id = ?",
                (kind, details, report_id),
            )

    def set_result(
        self,
        report_id: int,
        status: str,
        note: str,
        reviewer_id: int | None,
        reviewer_name: str,
    ) -> None:
        """Accept, reject or reopen a report. This also marks it ready."""
        with self.conn:
            self.conn.execute(
                "UPDATE reports SET status = ?, note = ?, ready = 1, reviewer_id = ?,"
                " reviewer_name = ? WHERE id = ?",
                (status, note, reviewer_id, reviewer_name, report_id),
            )

    def set_ready(self, report_id: int, ready: bool = True) -> None:
        with self.conn:
            self.conn.execute("UPDATE reports SET ready = ? WHERE id = ?", (ready, report_id))

    def set_todo(self, report_id: int, todo_id: int | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE reports SET todo_id = ? WHERE id = ?", (todo_id, report_id))

    def set_log(self, report_id: int, log_id: int | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE reports SET log_id = ? WHERE id = ?", (log_id, report_id))

    def delete_report(self, report_id: int) -> None:
        """Mark a report as deleted. Its text is kept, but it no longer counts."""
        with self.conn:
            self.conn.execute("UPDATE reports SET status = 'deleted' WHERE id = ?", (report_id,))

    def delete_reports_in(self, thread_id: int) -> None:
        """Mark every report in a forum post as deleted."""
        with self.conn:
            self.conn.execute(
                "UPDATE reports SET status = 'deleted' WHERE post_id IN"
                " (SELECT id FROM posts WHERE thread_id = ?)",
                (thread_id,),
            )

    def rename_post(self, post: Post, book: str, exercise: str) -> None:
        """Give a post and its reports to another exercise. Deleted reports stay behind."""
        with self.conn:
            new_id = self.save_post(book, exercise, post.thread_id)
            self.conn.execute(
                "UPDATE reports SET post_id = ? WHERE post_id = ? AND status != 'deleted'",
                (new_id, post.id),
            )
            # Reports need a post, so the old one is only removed if nothing stayed behind.
            self.conn.execute("UPDATE posts SET thread_id = 0 WHERE id = ?", (post.id,))
            self.conn.execute(
                "DELETE FROM posts WHERE id = ? AND id NOT IN (SELECT post_id FROM reports)",
                (post.id,),
            )

    def move_report(
        self, report_id: int, *, book: str, exercise: str, thread_id: int, message_id: int
    ) -> None:
        """Give one report to another exercise, where it was reposted as message_id."""
        with self.conn:
            self.conn.execute(
                "UPDATE reports SET post_id = ?, message_id = ? WHERE id = ?",
                (self.save_post(book, exercise, thread_id), message_id, report_id),
            )
