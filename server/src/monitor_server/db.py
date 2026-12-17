"""Server database: schema init + migrations + first admin.

Run `python -m monitor_server.db` to create (or upgrade) the schema. If no admin
exists yet, it prompts for the first admin's username and password.
Migrations are tracked with SQLite's PRAGMA user_version. All connections go
through sqlite_util.get_connection (WAL, synchronous=FULL, busy_timeout).
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from monitor_server import config, sqlite_util

log = logging.getLogger(__name__)

# Each entry upgrades the schema by one version. Append, never edit.
MIGRATIONS: list[str] = [
    # v1: initial schema (CLAUDE.md section 7)
    """
    CREATE TABLE users (
      id            INTEGER PRIMARY KEY,
      username      TEXT UNIQUE NOT NULL,
      password_hash TEXT NOT NULL,
      role          TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
      display_name  TEXT,
      created_at    TEXT NOT NULL
    );

    CREATE TABLE devices (
      id          INTEGER PRIMARY KEY,
      user_id     INTEGER NOT NULL REFERENCES users(id),
      device_name TEXT NOT NULL,
      created_at  TEXT NOT NULL,
      last_seen   TEXT
    );

    CREATE TABLE auth_sessions (
      id         INTEGER PRIMARY KEY,
      user_id    INTEGER NOT NULL REFERENCES users(id),
      device_id  INTEGER REFERENCES devices(id),
      login_at   TEXT NOT NULL,
      logout_at  TEXT
    );

    CREATE TABLE activity_events (
      id              INTEGER PRIMARY KEY,
      user_id         INTEGER NOT NULL REFERENCES users(id),
      device_id       INTEGER REFERENCES devices(id),
      session_id      INTEGER REFERENCES auth_sessions(id),
      source          TEXT NOT NULL,
      app_name        TEXT,
      title           TEXT,
      extra           TEXT,
      start_ts        TEXT NOT NULL,
      end_ts          TEXT,
      duration_sec    INTEGER,
      client_event_id TEXT
    );
    CREATE INDEX idx_events_user  ON activity_events(user_id);
    CREATE INDEX idx_events_start ON activity_events(start_ts);
    CREATE UNIQUE INDEX idx_events_dedup ON activity_events(user_id, client_event_id);
    """,
    # v2: one device row per (user, name), so login can upsert it.
    """
    CREATE UNIQUE INDEX idx_devices_user_name ON devices(user_id, device_name);
    """,
    # v3: fast "has this user ever focused a window of this app?" lookups.
    """
    CREATE INDEX idx_events_user_source_app ON activity_events(user_id, source, app_name);
    """,
]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def connect(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Tuned connection that commits/rolls back and is always closed."""
    s = config.settings
    with sqlite_util.get_connection(db_path or s.db_path, s.db_busy_timeout_ms) as conn:
        yield conn


def init_db(db_path: Path | None = None) -> int:
    """Apply pending migrations (safe to run concurrently). Returns the schema version."""
    with connect(db_path) as conn:
        return sqlite_util.apply_migrations(conn, MIGRATIONS)


def list_tables(db_path: Path | None = None) -> list[str]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    return [r["name"] for r in rows]


def main(argv: list[str] | None = None) -> None:
    from monitor_server import manage  # avoids an import cycle

    parser = argparse.ArgumentParser(prog="python -m monitor_server.db")
    parser.add_argument(
        "--admin-username", help="first admin's username (default: prompt)"
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the first admin's password from stdin instead of prompting",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    version = init_db()
    log.info("Server DB ready at %s (schema v%d)", config.settings.db_path, version)
    log.info("Tables: %s", ", ".join(list_tables()))

    seed = config.seed_admin_credentials()
    if seed is not None:
        try:
            with connect() as conn:
                created = manage.seed_admin(conn, *seed)
        except manage.UserError as exc:
            raise SystemExit(f"SEED_ADMIN_USERNAME/PASSWORD: {exc}") from None
        name = manage.normalize_username(seed[0])
        if created:
            log.info(
                "Created admin '%s' from SEED_ADMIN_USERNAME/SEED_ADMIN_PASSWORD.", name
            )
            log.info(
                "Change that password now: dashboard > Password (or manage set-password)."
            )
        else:
            log.info("User '%s' already exists; left unchanged.", name)
        return
    with connect() as conn:
        if manage.admin_exists(conn):
            log.info("An admin account already exists.")
            return
    if not (sys.stdin.isatty() or args.password_stdin):
        log.warning(
            "No admin yet. Re-run interactively (or with --password-stdin) to create one."
        )
        return
    print("\nNo admin account yet. Create the first admin.")
    username = args.admin_username or manage.prompt_username(default="admin")
    password = manage.read_new_password(args.password_stdin)
    with connect() as conn:
        manage.create_user(conn, username, password, role="admin")
    log.info("Created admin '%s'.", manage.normalize_username(username))


if __name__ == "__main__":
    main()
