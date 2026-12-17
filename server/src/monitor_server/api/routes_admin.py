"""Admin-only actions. POST /api/users/{user_id}/revoke ends all of a user's logins.

Bearer token only (like every write). The dashboard reaches the same action
through its CSRF-protected form post in web/app.py.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from monitor_server import db, manage
from monitor_server.deps import AdminDep
from monitor_server.models import RevokeOut

router = APIRouter(prefix="/api", tags=["admin"])


def revoke_user(user_id: int) -> RevokeOut:
    """End every open session of user_id (agents + dashboard). 404 if no such user."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id, username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="No such user"
            )
        ended = manage.revoke_sessions(conn, user_id)
        conn.commit()
    return RevokeOut(user_id=row["id"], username=row["username"], sessions_ended=ended)


@router.post("/users/{user_id}/revoke", response_model=RevokeOut)
def revoke(user_id: int, _admin: AdminDep) -> RevokeOut:
    """Force-logout: the user's agents get 401 at their next sync and stop recording."""
    return revoke_user(user_id)
