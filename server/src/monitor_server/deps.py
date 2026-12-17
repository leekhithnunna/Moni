"""FastAPI dependencies: authentication and role-based access control.

Every access-control decision lives here (CLAUDE.md section 9), not in routes
or templates:
- current_user: valid JWT AND its auth_session still open (logout revokes it).
- require_admin: 403 unless the caller's role is 'admin'.
- scope_user_id: which user's data a request may read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from monitor_server import auth, db

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    role: str
    session_id: int
    device_id: int | None  # None for web dashboard sessions

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


# The dashboard's cookie authenticates read-only requests only. Anything that
# writes needs a Bearer token, so a cross-site form post can't use the cookie.
_COOKIE_METHODS = {"GET", "HEAD"}


def user_from_token(token: str) -> CurrentUser:
    """Validate a JWT and its session; raises 401 if either is no good."""
    try:
        claims = auth.decode_token(token)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token expired") from None
    except jwt.InvalidTokenError:
        raise _unauthorized("Invalid token") from None

    with db.connect() as conn:
        row = conn.execute(
            "SELECT u.id, u.username, u.role, s.logout_at FROM auth_sessions s "
            "JOIN users u ON u.id = s.user_id WHERE s.id = ? AND u.id = ?",
            (claims.session_id, claims.user_id),
        ).fetchone()
    if row is None or row["logout_at"] is not None:
        raise _unauthorized("Session ended; log in again")
    # Role comes from the DB, not the token, so a role change applies at once.
    return CurrentUser(
        id=row["id"],
        username=row["username"],
        role=row["role"],
        session_id=claims.session_id,
        device_id=claims.device_id,
    )


def current_user(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """Bearer JWT (agents, curl), or the dashboard cookie on GET/HEAD."""
    token = creds.credentials if creds is not None else None
    if token is None and request.method in _COOKIE_METHODS:
        token = auth.read_session_cookie(request.cookies.get(auth.SESSION_COOKIE))
    if token is None:
        raise _unauthorized("Missing bearer token")
    return user_from_token(token)


def require_admin(user: Annotated[CurrentUser, Depends(current_user)]) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin only")
    return user


def dashboard_form_user(
    request: Request, csrf: Annotated[str, Form(max_length=512)] = ""
) -> CurrentUser:
    """Anyone acting through a dashboard form post: session cookie + CSRF token.

    The cookie alone never authorizes a write (SameSite=Strict is the first line;
    the per-session CSRF token is the second). Used only by the documented
    dashboard form routes (CLAUDE.md section 8).
    """
    token = auth.read_session_cookie(request.cookies.get(auth.SESSION_COOKIE))
    if token is None:
        raise _unauthorized("Not signed in")
    user = user_from_token(token)
    if not auth.csrf_valid(csrf, user.session_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bad or missing CSRF token"
        )
    return user


def dashboard_form_admin(
    user: Annotated[CurrentUser, Depends(dashboard_form_user)],
) -> CurrentUser:
    """Admin acting through a dashboard form post (cookie + CSRF + admin role)."""
    return require_admin(user)


def require_agent(user: Annotated[CurrentUser, Depends(current_user)]) -> CurrentUser:
    """Only an agent login (tied to a device) may upload events."""
    if user.device_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only agent logins can upload events",
        )
    return user


# Use these in route signatures: `user: UserDep` / `admin: AdminDep` / `agent: AgentDep`.
UserDep = Annotated[CurrentUser, Depends(current_user)]
AdminDep = Annotated[CurrentUser, Depends(require_admin)]
AgentDep = Annotated[CurrentUser, Depends(require_agent)]
DashboardAdminDep = Annotated[CurrentUser, Depends(dashboard_form_admin)]
DashboardUserDep = Annotated[CurrentUser, Depends(dashboard_form_user)]


def scope_user_id(requested_user_id: int | None, user: CurrentUser) -> int | None:
    """User id a read is restricted to; None means all users (admins only).

    A 'user' is always restricted to themselves and gets 403 for asking about
    anyone else. An 'admin' gets exactly what they asked for.
    """
    if user.is_admin:
        return requested_user_id
    if requested_user_id is not None and requested_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only read your own events",
        )
    return user.id
