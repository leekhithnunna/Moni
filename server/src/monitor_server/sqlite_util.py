"""SQLite helpers that are safe to use inside a cloud-synced folder (Google Drive).

- WAL journal: readers never block the writer, and a crash cannot leave a torn
  main file.
- synchronous=FULL: every commit is flushed to disk before it returns.
- busy_timeout: wait for a lock (for example while the sync client reads the
  file) instead of failing at once with "database is locked".
- Every connection is closed when its `with` block exits. A closed last
  connection checkpoints the WAL back into the main .db file, so the sync
  client mostly sees one complete file.

Shared by agent and server: monitor_agent/sqlite_util.py and
monitor_server/sqlite_util.py must stay byte-identical (a test checks this).
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


_WAL_RETRY_SLEEP_S = 0.05


def _ensure_wal(conn: sqlite3.Connection, busy_timeout_ms: int) -> None:
    """Switch to WAL once (it persists in the file). Switching ignores
    busy_timeout, so retry by hand if another process is doing the same."""
    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
        return
    deadline = time.monotonic() + busy_timeout_ms / 1000
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_WAL_RETRY_SLEEP_S)


@contextmanager
def get_connection(db_path: Path, busy_timeout_ms: int) -> Iterator[sqlite3.Connection]:
    """Open a tuned connection; commit on success, roll back on error, always close."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=busy_timeout_ms / 1000)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        _ensure_wal(conn, busy_timeout_ms)
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _statements(script: str) -> Iterator[str]:
    """Split a migration script into complete SQL statements."""
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                yield buf.strip()
            buf = ""
    if buf.strip():
        raise ValueError(f"Incomplete SQL statement in migration: {buf.strip()[:80]}")


def apply_migrations(conn: sqlite3.Connection, migrations: list[str]) -> int:
    """Bring the schema up to len(migrations), tracked in PRAGMA user_version.

    Safe when two processes start at once (e.g. the collector loop and the
    browser native host): BEGIN IMMEDIATE takes the write lock first, then the
    version is read again, so each migration runs exactly once and all of it
    or none of it is applied. Returns the resulting version.
    """
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for version, script in enumerate(migrations, start=1):
            if version <= current:
                continue
            log.info("Applying migration v%d to %s", version, _db_name(conn))
            for statement in _statements(script):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _db_name(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    return Path(row[2]).name if row and row[2] else "database"


def checkpoint(db_path: Path, busy_timeout_ms: int) -> None:
    """Fold the WAL into the main file and truncate it (call on shutdown)."""
    if not db_path.exists():
        return
    with get_connection(db_path, busy_timeout_ms) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def backup_database(
    db_path: Path, backup_dir: Path, keep: int, busy_timeout_ms: int
) -> Path | None:
    """Copy db_path to backup_dir/<stem>-YYYYMMDD-HHMMSS.db and keep the newest `keep`.

    Uses SQLite's online backup API rather than a file copy, so the snapshot is
    consistent and includes anything still in the WAL. Returns the backup path,
    or None if there was no database to back up.
    """
    if not db_path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{db_path.stem}-{stamp}.db"

    with get_connection(db_path, busy_timeout_ms) as src:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()

    # Timestamped names sort chronologically.
    backups = sorted(backup_dir.glob(f"{db_path.stem}-*.db"))
    for old in backups[:-keep] if keep > 0 else backups:
        try:
            old.unlink()
        except OSError as exc:  # e.g. the sync client holds it open
            log.warning("Could not delete old backup %s: %s", old, exc)
    log.info("Backed up %s -> %s", db_path.name, target)
    return target
