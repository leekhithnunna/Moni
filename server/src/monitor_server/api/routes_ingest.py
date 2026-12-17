"""POST /events: agents upload events (Bearer JWT).

Upserts on (user_id, client_event_id); user_id always comes from the token.
A re-sent event never creates a second row, and updates only move forward,
so an older copy arriving late can never undo a newer one:
- end_ts/duration_sec change only to a later end (an open copy can't reopen it).
- extra.has_visible_window is sticky: once true it stays true.
All other columns keep their first-seen values.
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Body

from monitor_server import config, db
from monitor_server.deps import AgentDep
from monitor_server.models import EventIn, IngestResponse, iso

router = APIRouter(tags=["ingest"])

UPSERT_SQL = """
INSERT INTO activity_events
  (user_id, device_id, session_id, source, app_name, title, extra,
   start_ts, end_ts, duration_sec, client_event_id)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(user_id, client_event_id) DO UPDATE SET
  end_ts = CASE WHEN {later_end} THEN excluded.end_ts ELSE activity_events.end_ts END,
  duration_sec = CASE WHEN {later_end}
                 THEN excluded.duration_sec ELSE activity_events.duration_sec END,
  extra = CASE
    WHEN json_extract(excluded.extra, '$.has_visible_window') = 1
     AND COALESCE(json_extract(activity_events.extra, '$.has_visible_window'), 0) != 1
    THEN json_set(COALESCE(activity_events.extra, '{{}}'), '$.has_visible_window', json('true'))
    ELSE activity_events.extra END
""".format(
    later_end="excluded.end_ts IS NOT NULL AND "
    "(activity_events.end_ts IS NULL OR excluded.end_ts > activity_events.end_ts)"
)


@router.post("/events", response_model=IngestResponse)
def ingest_events(
    events: Annotated[list[EventIn], Body(max_length=config.settings.ingest_max_batch)],
    user: AgentDep,
) -> IngestResponse:
    rows = [
        (
            user.id,
            user.device_id,
            user.session_id,
            ev.source,
            ev.app_name,
            ev.title,
            json.dumps(ev.extra) if ev.extra is not None else None,
            iso(ev.start_ts),
            iso(ev.end_ts),
            ev.duration_sec,
            ev.client_event_id,
        )
        for ev in events
    ]
    with db.connect() as conn:
        conn.executemany(UPSERT_SQL, rows)
        conn.execute(
            "UPDATE devices SET last_seen = ? WHERE id = ?",
            (db.now_iso(), user.device_id),
        )
        conn.commit()
    return IngestResponse(accepted=len(rows))
