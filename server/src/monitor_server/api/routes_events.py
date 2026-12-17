"""Role-scoped reads: GET /api/events, /api/totals, /api/daily, /api/me;
GET /api/users is admin only. CSV exports (routes_export.py) reuse scoped_filters.

Every read builds its WHERE clause with scoped_filters(), which always applies
deps.scope_user_id first, so the dashboard and curl get the same isolation.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from monitor_server import config, db, manage
from monitor_server.deps import AdminDep, CurrentUser, UserDep, scope_user_id
from monitor_server.models import (
    DailyOut,
    EventOut,
    MeOut,
    Source,
    TotalOut,
    UserOut,
    iso,
)

router = APIRouter(prefix="/api", tags=["events"])

FromParam = Annotated[datetime | None, Query(alias="from")]
VisibleOnlyParam = Annotated[
    bool,
    Query(
        description="Hide 'process' events for background helpers: keep only apps the "
        "agent saw with a visible window, or whose window this user has focused. "
        "Other sources are unaffected."
    ),
]

# A process is a "visible-window" app if the agent flagged it
# (extra.has_visible_window), or this same user has focused a window of an app
# with that name. The second check covers events from before the flag existed
# and Store apps whose window belongs to a host process.
_VISIBLE_SQL = (
    "(e.source != 'process'"
    " OR json_extract(e.extra, '$.has_visible_window') = 1"
    " OR EXISTS (SELECT 1 FROM activity_events w WHERE w.user_id = e.user_id"
    " AND w.source = 'window' AND w.app_name = e.app_name))"
)


def scoped_filters(
    user: CurrentUser,
    user_id: int | None,
    from_: datetime | None,
    to: datetime | None,
    source: str | None,
    visible_only: bool,
) -> tuple[str, list[object]]:
    """WHERE clause + params. Times filter on start_ts in [from, to)."""
    where: list[str] = []
    params: list[object] = []
    scoped = scope_user_id(user_id, user)  # 403s a 'user' asking about someone else
    if scoped is not None:
        where.append("e.user_id = ?")
        params.append(scoped)
    if from_ is not None:
        where.append("e.start_ts >= ?")
        params.append(iso(from_))
    if to is not None:
        where.append("e.start_ts < ?")
        params.append(iso(to))
    if source is not None:
        where.append("e.source = ?")
        params.append(source)
    if visible_only:
        where.append(_VISIBLE_SQL)
    return (" WHERE " + " AND ".join(where)) if where else "", params


@router.get("/events", response_model=list[EventOut])
def list_events(
    user: UserDep,
    user_id: int | None = None,
    from_: FromParam = None,
    to: datetime | None = None,
    source: Source | None = None,
    visible_only: VisibleOnlyParam = False,
    limit: Annotated[int, Query(ge=1, le=config.settings.events_max_limit)] = 500,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[EventOut]:
    """Events newest first.

    'user' role: always their own (403 if user_id names someone else).
    'admin' role: user_id filters to one user; omit it for everyone.
    """
    where, params = scoped_filters(user, user_id, from_, to, source, visible_only)
    sql = (
        "SELECT e.*, u.username, d.device_name FROM activity_events e "
        "JOIN users u ON u.id = e.user_id LEFT JOIN devices d ON d.id = e.device_id"
        f"{where} ORDER BY e.start_ts DESC, e.id DESC LIMIT ? OFFSET ?"
    )
    with db.connect() as conn:
        rows = conn.execute(sql, [*params, limit, offset]).fetchall()
    return [
        EventOut(
            id=r["id"],
            user_id=r["user_id"],
            username=r["username"],
            device_name=r["device_name"],
            source=r["source"],
            app_name=r["app_name"],
            title=r["title"],
            extra=json.loads(r["extra"]) if r["extra"] else None,
            start_ts=r["start_ts"],
            end_ts=r["end_ts"],
            duration_sec=r["duration_sec"],
        )
        for r in rows
    ]


_DOMAIN_SQL = "json_extract(e.extra, '$.domain')"
# group_by -> (user_id, username, app_name, domain, GROUP BY)
_GROUPS = {
    "app": ("NULL", "NULL", "e.app_name", "NULL", "e.app_name"),
    "user": ("e.user_id", "u.username", "NULL", "NULL", "e.user_id"),
    "user_app": (
        "e.user_id",
        "u.username",
        "e.app_name",
        "NULL",
        "e.user_id, e.app_name",
    ),
    "domain": ("NULL", "NULL", "NULL", _DOMAIN_SQL, _DOMAIN_SQL),
}


@router.get("/totals", response_model=list[TotalOut])
def totals(
    user: UserDep,
    user_id: int | None = None,
    from_: FromParam = None,
    to: datetime | None = None,
    source: Source = "window",
    group_by: Literal["app", "user", "user_app", "domain"] = "app",
    visible_only: VisibleOnlyParam = False,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[TotalOut]:
    """Summed duration_sec of closed events, largest first. Same scoping as /api/events.

    source=window gives time in focus; source=idle gives idle time;
    source=process gives how long apps were open (closed ones only);
    source=browser&group_by=domain gives time per website.
    """
    where, params = scoped_filters(user, user_id, from_, to, source, visible_only)
    uid, uname, app, domain, group = _GROUPS[group_by]
    closed = (
        " AND e.duration_sec IS NOT NULL"
        if where
        else " WHERE e.duration_sec IS NOT NULL"
    )
    sql = (
        f"SELECT {uid} AS user_id, {uname} AS username, {app} AS app_name, "
        f"{domain} AS domain, "
        "SUM(e.duration_sec) AS total_sec, COUNT(*) AS events "
        "FROM activity_events e JOIN users u ON u.id = e.user_id"
        f"{where}{closed} GROUP BY {group} ORDER BY total_sec DESC LIMIT ?"
    )
    with db.connect() as conn:
        rows = conn.execute(sql, [*params, limit]).fetchall()
    return [TotalOut(**dict(r)) for r in rows]


@router.get("/daily", response_model=list[DailyOut])
def daily(
    user: UserDep,
    user_id: int | None = None,
    from_: FromParam = None,
    to: datetime | None = None,
    source: Source = "window",
    visible_only: VisibleOnlyParam = False,
    tz_offset: Annotated[
        int,
        Query(
            ge=-840,
            le=840,
            description="Viewer's UTC offset in minutes (e.g. 330 for UTC+5:30), "
            "so days follow their local calendar. An event counts on the day it started.",
        ),
    ] = 0,
) -> list[DailyOut]:
    """Summed duration_sec of closed events per local day, oldest first.
    Same scoping as /api/events. Days without activity are omitted."""
    where, params = scoped_filters(user, user_id, from_, to, source, visible_only)
    closed = " AND " if where else " WHERE "
    day = "date(e.start_ts, ?)"
    sql = (
        f"SELECT {day} AS day, SUM(e.duration_sec) AS total_sec, COUNT(*) AS events "
        f"FROM activity_events e{where}{closed}e.duration_sec IS NOT NULL "
        "GROUP BY day ORDER BY day"
    )
    with db.connect() as conn:
        rows = conn.execute(sql, [f"{tz_offset:+d} minutes", *params]).fetchall()
    return [DailyOut(**dict(r)) for r in rows]


@router.get("/users", response_model=list[UserOut])
def list_users(_admin: AdminDep) -> list[UserOut]:
    with db.connect() as conn:
        rows = manage.list_users(conn)
    return [UserOut(**dict(r)) for r in rows]


@router.get("/me", response_model=MeOut)
def me(user: UserDep) -> MeOut:
    return MeOut(
        id=user.id,
        username=user.username,
        role=user.role,
        session_id=user.session_id,
        device_id=user.device_id,
    )
