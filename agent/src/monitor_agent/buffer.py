"""Local SQLite buffer: offline-safe queue of events + agent state.

Run `python -m monitor_agent.buffer` to create (or upgrade) the schema.
Migrations are tracked with SQLite's PRAGMA user_version. All connections go
through sqlite_util.get_connection (WAL, synchronous=FULL, busy_timeout).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from monitor_agent import sqlite_util
from monitor_agent.config import settings

log = logging.getLogger(__name__)

# Each entry upgrades the schema by one version. Append, never edit.
MIGRATIONS: list[str] = [
    # v1: initial schema (CLAUDE.md section 7)
    """
    CREATE TABLE pending_events (
      client_event_id TEXT PRIMARY KEY,
      payload         TEXT NOT NULL,
      synced          INTEGER NOT NULL DEFAULT 0,
      created_at      TEXT NOT NULL
    );
    CREATE INDEX idx_pending_unsynced ON pending_events(synced, created_at);

    CREATE TABLE agent_state (
      id           INTEGER PRIMARY KEY CHECK (id = 1),
      is_logged_in INTEGER NOT NULL DEFAULT 0,
      username     TEXT,
      token        TEXT,
      consented    INTEGER NOT NULL DEFAULT 0
    );
    -- Single state row; the agent always starts logged out.
    INSERT INTO agent_state (id, is_logged_in, consented) VALUES (1, 0, 0);
    """,
    # v2: owner = username the event was recorded for (NULL = --force test data,
    # never uploaded). synced: 0 pending, 1 synced, -1 rejected by the server.
    """
    ALTER TABLE pending_events ADD COLUMN owner TEXT;
    ALTER TABLE agent_state ADD COLUMN consented_at TEXT;
    """,
    # v3: when an event's payload was last changed (closed, flagged visible).
    """
    ALTER TABLE pending_events ADD COLUMN updated_at TEXT;
    """,
    # v4: read position in append-only files (shell history). active = 0 while
    # not recording; the next active read starts again from the end of the file.
    """
    CREATE TABLE ingest_offsets (
      source     TEXT PRIMARY KEY,
      path       TEXT NOT NULL,
      offset     INTEGER NOT NULL,
      tail_hash  TEXT,
      active     INTEGER NOT NULL DEFAULT 0,
      updated_at TEXT NOT NULL
    );
    """,
    # v5: since = when the current tracking run started (ISO UTC). History lines
    # that carry their own timestamp (zsh/bash) older than this are skipped:
    # they were typed before recording started.
    """
    ALTER TABLE ingest_offsets ADD COLUMN since TEXT;
    """,
    # v6: paused = the logged-in user paused recording from the tray. Like a
    # logout for recording (the gate says no), but the login and syncing stay.
    """
    ALTER TABLE agent_state ADD COLUMN paused INTEGER NOT NULL DEFAULT 0;
    """,
]

SYNC_PENDING, SYNC_DONE, SYNC_REJECTED = 0, 1, -1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _path(db_path: Path | None) -> Path:
    return db_path or settings.token_store


@contextmanager
def connect(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Tuned connection that commits/rolls back and is always closed."""
    with sqlite_util.get_connection(
        _path(db_path), settings.db_busy_timeout_ms
    ) as conn:
        yield conn


def init_db(db_path: Path | None = None) -> int:
    """Apply pending migrations (safe to run concurrently). Returns the schema version."""
    with connect(db_path) as conn:
        return sqlite_util.apply_migrations(conn, MIGRATIONS)


def backup_on_startup(db_path: Path | None = None) -> Path | None:
    """Snapshot the buffer DB (if it exists) into the backup folder."""
    return sqlite_util.backup_database(
        _path(db_path),
        settings.backup_dir,
        settings.backup_keep,
        settings.db_busy_timeout_ms,
    )


def checkpoint(db_path: Path | None = None) -> None:
    sqlite_util.checkpoint(_path(db_path), settings.db_busy_timeout_ms)


# ---------- event queue ----------


def add_event(
    payload: dict[str, Any], db_path: Path | None = None, owner: str | None = None
) -> str:
    """Queue one event for `owner`; returns its client_event_id (uuid4)."""
    client_event_id = str(uuid.uuid4())
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO pending_events (client_event_id, payload, created_at, owner) "
            "VALUES (?, ?, ?, ?)",
            (client_event_id, json.dumps(payload), _now(), owner),
        )
    return client_event_id


def update_event(
    client_event_id: str, payload: dict[str, Any], db_path: Path | None = None
) -> None:
    """Replace an event's payload (e.g. close an open process event) and re-queue
    it, so the next sync re-sends it. The server upserts on client_event_id."""
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE pending_events SET payload = ?, synced = ?, updated_at = ? "
            "WHERE client_event_id = ?",
            (json.dumps(payload), SYNC_PENDING, _now(), client_event_id),
        )


@dataclass(frozen=True)
class QueuedEvent:
    client_event_id: str
    payload_json: str  # exactly as stored; used to detect updates made mid-sync

    def to_upload(self) -> dict[str, Any]:
        return {
            **json.loads(self.payload_json),
            "client_event_id": self.client_event_id,
        }


def get_unsynced(
    owner: str, limit: int = 500, db_path: Path | None = None
) -> list[QueuedEvent]:
    """Oldest-first pending events recorded for `owner`."""
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT client_event_id, payload FROM pending_events "
            "WHERE synced = ? AND owner = ? ORDER BY created_at, rowid LIMIT ?",
            (SYNC_PENDING, owner, limit),
        ).fetchall()
    return [QueuedEvent(r["client_event_id"], r["payload"]) for r in rows]


def mark_synced(
    events: list[QueuedEvent], db_path: Path | None = None, status: int = SYNC_DONE
) -> int:
    """Mark uploaded events. A row whose payload changed since it was read (it
    was updated mid-sync) stays pending, so the newer version is sent next time.
    Returns how many rows were marked."""
    if not events:
        return 0
    with connect(db_path) as conn:
        cur = conn.executemany(
            "UPDATE pending_events SET synced = ? WHERE client_event_id = ? AND payload = ?",
            [(status, e.client_event_id, e.payload_json) for e in events],
        )
        return cur.rowcount


def recent_events(limit: int = 20, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Newest-first events (synced or not), for reports."""
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT client_event_id, payload, synced, created_at, owner FROM pending_events "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {
            **json.loads(r["payload"]),
            "client_event_id": r["client_event_id"],
            "synced": r["synced"] == SYNC_DONE,
            "sync_status": r["synced"],
            "owner": r["owner"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


# ---------- file ingest offsets ----------


@dataclass(frozen=True)
class IngestOffset:
    source: str
    path: str
    offset: int
    tail_hash: str | None  # sha256 of the bytes just before offset (never the bytes)
    active: bool
    since: str | None = None  # ISO UTC start of the current tracking run


def get_ingest_offset(source: str, db_path: Path | None = None) -> IngestOffset | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT source, path, offset, tail_hash, active, since "
            "FROM ingest_offsets WHERE source = ?",
            (source,),
        ).fetchone()
    if row is None:
        return None
    return IngestOffset(
        row["source"],
        row["path"],
        row["offset"],
        row["tail_hash"],
        bool(row["active"]),
        row["since"],
    )


def _save_offset(conn: sqlite3.Connection, state: IngestOffset) -> None:
    conn.execute(
        "INSERT INTO ingest_offsets "
        "(source, path, offset, tail_hash, active, since, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
        "path = excluded.path, offset = excluded.offset, tail_hash = excluded.tail_hash, "
        "active = excluded.active, since = excluded.since, updated_at = excluded.updated_at",
        (
            state.source,
            state.path,
            state.offset,
            state.tail_hash,
            int(state.active),
            state.since,
            _now(),
        ),
    )


def save_ingest_offset(state: IngestOffset, db_path: Path | None = None) -> None:
    with connect(db_path) as conn:
        _save_offset(conn, state)


def add_events_and_offset(
    payloads: list[dict[str, Any]],
    owner: str | None,
    state: IngestOffset,
    db_path: Path | None = None,
) -> list[str]:
    """Queue events AND move the read offset in one transaction: both happen or
    neither does, so a crash can never duplicate or drop a command."""
    ids = [str(uuid.uuid4()) for _ in payloads]
    now = _now()
    with connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO pending_events (client_event_id, payload, created_at, owner) "
            "VALUES (?, ?, ?, ?)",
            [
                (cid, json.dumps(p), now, owner)
                for cid, p in zip(ids, payloads, strict=True)
            ],
        )
        _save_offset(conn, state)
    return ids


# ---------- agent state ----------


def get_state(db_path: Path | None = None) -> dict[str, Any]:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM agent_state WHERE id = 1").fetchone()
    return dict(row)


def is_logged_in(db_path: Path | None = None) -> bool:
    return bool(get_state(db_path)["is_logged_in"])


def set_consent(accepted: bool, db_path: Path | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE agent_state SET consented = ?, consented_at = ? WHERE id = 1",
            (int(accepted), _now() if accepted else None),
        )


def set_logged_in(username: str, token: str, db_path: Path | None = None) -> None:
    """Store the (already protected) token and mark the agent logged in."""
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE agent_state SET is_logged_in = 1, username = ?, token = ?, paused = 0 "
            "WHERE id = 1",
            (username, token),
        )


def set_paused(paused: bool, db_path: Path | None = None) -> None:
    """Tray Pause/Resume. A new login always starts unpaused."""
    with connect(db_path) as conn:
        conn.execute("UPDATE agent_state SET paused = ? WHERE id = 1", (int(paused),))


def is_paused(db_path: Path | None = None) -> bool:
    return bool(get_state(db_path).get("paused"))


def set_logged_out(db_path: Path | None = None) -> None:
    """Clear the token. The username is kept so the login prompt can suggest it."""
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE agent_state SET is_logged_in = 0, token = NULL WHERE id = 1"
        )


def counts(db_path: Path | None = None) -> tuple[int, int]:
    """(total events, events waiting to be uploaded)."""
    with connect(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM pending_events").fetchone()[0]
        # --force test data (owner NULL) never syncs, so it isn't "waiting".
        unsynced = conn.execute(
            "SELECT COUNT(*) FROM pending_events WHERE synced = ? AND owner IS NOT NULL",
            (SYNC_PENDING,),
        ).fetchone()[0]
    return total, unsynced


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    version = init_db()
    total, unsynced = counts()
    state = get_state()
    log.info("Agent buffer ready at %s (schema v%d)", settings.token_store, version)
    log.info("Events: %d total, %d unsynced", total, unsynced)
    log.info(
        "State: logged_in=%s consented=%s",
        bool(state["is_logged_in"]),
        bool(state["consented"]),
    )


if __name__ == "__main__":
    main()
