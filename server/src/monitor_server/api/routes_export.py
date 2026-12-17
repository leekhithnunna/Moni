"""CSV downloads of what the dashboard shows. Read-only GETs, role-scoped exactly
like /api/events: a 'user' gets only their own rows (403 for anyone else's
user_id), an 'admin' one user or everyone.

    GET /api/export/events.csv?user_id=&from=&to=&source=&visible_only=
    GET /api/export/totals.csv?user_id=&from=&to=      time by app + time by site

Agent-supplied text (titles, app names, URLs) can start with = + - @, which
spreadsheet apps would run as a formula; such cells get a leading apostrophe.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response

from monitor_server import config, db
from monitor_server.api.routes_events import FromParam, VisibleOnlyParam, scoped_filters
from monitor_server.deps import UserDep, scope_user_id
from monitor_server.models import Source

router = APIRouter(prefix="/api/export", tags=["export"])

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_.-]+")

EVENT_COLUMNS = [
    "start_utc",
    "end_utc",
    "duration_sec",
    "user",
    "device",
    "source",
    "app",
    "title",
    "domain",
    "url",
]
TOTAL_COLUMNS = ["kind", "user", "name", "total_sec", "duration", "events"]


def safe_cell(value: object) -> object:
    """Neutralise spreadsheet formulas in text cells (CSV injection)."""
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def _hms(seconds: int) -> str:
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}"


def _csv_response(
    rows: list[list[object]], header: list[str], filename: str
) -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows([safe_cell(v) for v in row] for row in rows)
    # BOM so Excel opens UTF-8 titles correctly; other tools ignore it.
    body = "﻿" + buf.getvalue()
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


def _filename(kind: str, who: str, from_: datetime | None, to: datetime | None) -> str:
    span = (
        "_".join(d.date().isoformat() for d in (from_, to) if d is not None)
        or "all-time"
    )
    return _UNSAFE_FILENAME.sub("-", f"monitor-{kind}-{who}-{span}") + ".csv"


def _who(scoped: int | None) -> str:
    """Filename part: the exported user's name, or all-users (admin, no user_id)."""
    if scoped is None:
        return "all-users"
    with db.connect() as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE id = ?", (scoped,)
        ).fetchone()
    return row["username"] if row else f"user-{scoped}"


@router.get("/events.csv", response_class=Response)
def export_events(
    user: UserDep,
    user_id: int | None = None,
    from_: FromParam = None,
    to: datetime | None = None,
    source: Source | None = None,
    visible_only: VisibleOnlyParam = False,
    limit: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    """The filtered event list, newest first (at most EXPORT_MAX_ROWS)."""
    where, params = scoped_filters(user, user_id, from_, to, source, visible_only)
    cap = min(limit or config.settings.export_max_rows, config.settings.export_max_rows)
    sql = (
        "SELECT e.*, u.username, d.device_name FROM activity_events e "
        "JOIN users u ON u.id = e.user_id LEFT JOIN devices d ON d.id = e.device_id"
        f"{where} ORDER BY e.start_ts DESC, e.id DESC LIMIT ?"
    )
    with db.connect() as conn:
        found = conn.execute(sql, [*params, cap]).fetchall()
    rows: list[list[object]] = []
    for r in found:
        extra = json.loads(r["extra"]) if r["extra"] else {}
        rows.append(
            [
                r["start_ts"],
                r["end_ts"],
                r["duration_sec"],
                r["username"],
                r["device_name"],
                r["source"],
                r["app_name"],
                r["title"],
                extra.get("domain"),
                extra.get("url"),
            ]
        )
    who = _who(scope_user_id(user_id, user))
    return _csv_response(rows, EVENT_COLUMNS, _filename("events", who, from_, to))


# kind -> (source, name expression)
_TOTAL_KINDS = {
    "app": ("window", "e.app_name"),
    "site": ("browser", "json_extract(e.extra, '$.domain')"),
}


@router.get("/totals.csv", response_class=Response)
def export_totals(
    user: UserDep,
    user_id: int | None = None,
    from_: FromParam = None,
    to: datetime | None = None,
) -> Response:
    """Time by app (focused windows) and time by site (active browser tab), per user."""
    rows: list[list[object]] = []
    with db.connect() as conn:
        for kind, (source, name) in _TOTAL_KINDS.items():
            where, params = scoped_filters(user, user_id, from_, to, source, False)
            sql = (
                f"SELECT u.username, {name} AS name, SUM(e.duration_sec) AS total_sec, "
                "COUNT(*) AS events FROM activity_events e "
                f"JOIN users u ON u.id = e.user_id{where} "
                "AND e.duration_sec IS NOT NULL "
                f"GROUP BY e.user_id, {name} ORDER BY u.username, total_sec DESC"
            )
            for r in conn.execute(sql, params).fetchall():
                rows.append(
                    [
                        kind,
                        r["username"],
                        r["name"],
                        r["total_sec"],
                        _hms(r["total_sec"]),
                        r["events"],
                    ]
                )
    who = _who(scope_user_id(user_id, user))
    return _csv_response(rows, TOTAL_COLUMNS, _filename("totals", who, from_, to))
