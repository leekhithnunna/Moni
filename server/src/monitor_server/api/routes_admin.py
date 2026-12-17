"""Admin-only user management (all behind require_admin, Bearer token only):

    POST /api/users                    create a user (or admin)
    POST /api/users/{user_id}/role     promote/demote; never the last admin (409)
    POST /api/users/{user_id}/revoke   force-logout: end all of a user's logins

The dashboard's Users page reaches the same functions through CSRF-protected
form posts in web/app.py (documented exceptions to the read-only cookie rule).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from monitor_server import db, manage
from monitor_server.deps import AdminDep
from monitor_server.models import RevokeOut, RoleChange, UserCreate, UserRoleOut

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


def create_user(body: UserCreate) -> UserRoleOut:
    """400 for a bad name/password, 409 if the name is taken."""
    try:
        with db.connect() as conn:
            new_id = manage.create_user(
                conn, body.username, body.password, body.role, body.display_name
            )
    except manage.UserError as exc:
        code = status.HTTP_409_CONFLICT if "already exists" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from None
    return UserRoleOut(
        user_id=new_id,
        username=manage.normalize_username(body.username),
        role=body.role,
    )


def change_role(user_id: int, role: str) -> UserRoleOut:
    """404 unknown user, 409 when it would demote the last admin."""
    try:
        with db.connect() as conn:
            row = manage.set_role_by_id(conn, user_id, role)
    except manage.LastAdminError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from None
    except manage.UserError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from None
    return UserRoleOut(user_id=row["id"], username=row["username"], role=row["role"])


@router.post("/users", response_model=UserRoleOut, status_code=status.HTTP_201_CREATED)
def create(body: UserCreate, _admin: AdminDep) -> UserRoleOut:
    return create_user(body)


@router.post("/users/{user_id}/role", response_model=UserRoleOut)
def set_role(user_id: int, body: RoleChange, _admin: AdminDep) -> UserRoleOut:
    """Takes effect at once: roles are read from the DB on every request."""
    return change_role(user_id, body.role)


@router.post("/users/{user_id}/revoke", response_model=RevokeOut)
def revoke(user_id: int, _admin: AdminDep) -> RevokeOut:
    """Force-logout: the user's agents get 401 at their next sync and stop recording."""
    return revoke_user(user_id)
