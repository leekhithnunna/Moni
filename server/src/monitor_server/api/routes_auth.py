"""POST /auth/login -> JWT, POST /auth/logout.

open_session/close_session are shared with the web dashboard's login form.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter, HTTPException, Response, status

from monitor_server import auth, db, manage
from monitor_server.deps import UserDep
from monitor_server.manage import normalize_username
from monitor_server.models import LoginRequest, LoginResponse, PasswordChange

router = APIRouter(prefix="/auth", tags=["auth"])


class InvalidLogin(Exception):
    pass


@dataclass(frozen=True)
class OpenedSession:
    token: str
    role: str
    expires_at: datetime


def _upsert_device(
    conn: sqlite3.Connection, user_id: int, device_name: str, now: str
) -> int:
    conn.execute(
        "INSERT INTO devices (user_id, device_name, created_at, last_seen) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id, device_name) DO UPDATE SET last_seen = excluded.last_seen",
        (user_id, device_name, now, now),
    )
    row = conn.execute(
        "SELECT id FROM devices WHERE user_id = ? AND device_name = ?",
        (user_id, device_name),
    ).fetchone()
    return int(row["id"])


def open_session(
    username: str, password: str, device_name: str | None
) -> OpenedSession:
    """Check the password and open an auth_sessions row.

    device_name=None is a web dashboard session: no device row, and it can read
    but not upload events. Raises InvalidLogin with no hint about which part
    was wrong.
    """
    with db.connect() as conn:
        user = conn.execute(
            "SELECT id, password_hash, role FROM users WHERE username = ?",
            (normalize_username(username),),
        ).fetchone()
        if user is None:
            auth.burn_verify(password)
            raise InvalidLogin
        if not auth.verify_password(user["password_hash"], password):
            raise InvalidLogin
        if auth.needs_rehash(user["password_hash"]):
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (auth.hash_password(password), user["id"]),
            )

        now = db.now_iso()
        device_id: int | None = None
        if device_name is not None:
            device_id = _upsert_device(conn, user["id"], device_name.strip(), now)
            # One live agent session per user+device: a new login revokes the old token.
            conn.execute(
                "UPDATE auth_sessions SET logout_at = ? "
                "WHERE user_id = ? AND device_id = ? AND logout_at IS NULL",
                (now, user["id"], device_id),
            )
        cur = conn.execute(
            "INSERT INTO auth_sessions (user_id, device_id, login_at) VALUES (?, ?, ?)",
            (user["id"], device_id, now),
        )
        token, expires_at = auth.issue_token(user["id"], int(cur.lastrowid), device_id)
        conn.commit()
    return OpenedSession(token=token, role=user["role"], expires_at=expires_at)


def close_session(session_id: int) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE auth_sessions SET logout_at = ? WHERE id = ? AND logout_at IS NULL",
            (db.now_iso(), session_id),
        )
        conn.commit()


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest) -> LoginResponse:
    try:
        opened = open_session(body.username, body.password, body.device_name)
    except InvalidLogin:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        ) from None
    return LoginResponse(
        token=opened.token, role=opened.role, expires_at=opened.expires_at
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(user: UserDep) -> Response:
    close_session(user.session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def change_password(user_id: int, current_password: str, new_password: str) -> None:
    """Shared by the API and the dashboard form. Raises manage.UserError."""
    with db.connect() as conn:
        manage.change_own_password(conn, user_id, current_password, new_password)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def password(body: PasswordChange, user: UserDep) -> Response:
    """Change your own password (Bearer). Ends all your sessions: every token,
    including the one that made this call, stops working; log in again."""
    try:
        change_password(user.id, body.current_password, body.new_password)
    except manage.UserError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
