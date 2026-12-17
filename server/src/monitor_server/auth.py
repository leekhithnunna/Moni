"""Password hashing (argon2) and JWT issue/verify. Role checks live in deps.py."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from itsdangerous import BadSignature, URLSafeTimedSerializer

from monitor_server import config

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


@cache
def _dummy_hash() -> str:
    return _hasher.hash("timing-equalizer-not-a-real-password")


def burn_verify(password: str) -> None:
    """Spend the same time as a real check, so unknown usernames aren't revealed by timing."""
    verify_password(_dummy_hash(), password)


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    session_id: int
    device_id: int | None  # None = web dashboard session (not an agent)
    expires_at: datetime


def issue_token(
    user_id: int, session_id: int, device_id: int | None
) -> tuple[str, datetime]:
    s = config.settings
    now = datetime.now(UTC)
    expires = now + timedelta(hours=s.jwt_expiry_hours)
    claims = {
        "sub": str(user_id),
        "sid": session_id,
        "did": device_id,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    token = jwt.encode(claims, s.jwt_secret, algorithm=config.JWT_ALGORITHM)
    return token, expires.replace(microsecond=0)


def decode_token(token: str) -> TokenClaims:
    """Verify signature and expiry. Raises jwt.InvalidTokenError on any problem."""
    data = jwt.decode(
        token,
        config.settings.jwt_secret,
        algorithms=[config.JWT_ALGORITHM],
        options={"require": ["sub", "sid", "exp"]},
    )
    try:
        return TokenClaims(
            user_id=int(data["sub"]),
            session_id=int(data["sid"]),
            device_id=int(data["did"]) if data.get("did") is not None else None,
            expires_at=datetime.fromtimestamp(data["exp"], tz=UTC),
        )
    except (TypeError, ValueError) as exc:
        raise jwt.InvalidTokenError("malformed claims") from exc


# ---------- dashboard session cookie ----------

SESSION_COOKIE = "monitor_session"
_COOKIE_SALT = "monitor-dashboard-session"


def _cookie_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.settings.session_secret, salt=_COOKIE_SALT)


def session_cookie_max_age() -> int:
    return config.settings.jwt_expiry_hours * 3600


def make_session_cookie(token: str) -> str:
    """Sign the dashboard session's JWT into a cookie value (SESSION_SECRET)."""
    return _cookie_serializer().dumps({"t": token})


def read_session_cookie(value: str | None) -> str | None:
    """The JWT inside a valid, unexpired cookie, else None."""
    if not value:
        return None
    try:
        data = _cookie_serializer().loads(value, max_age=session_cookie_max_age())
    except BadSignature:  # also covers SignatureExpired
        return None
    token = data.get("t") if isinstance(data, dict) else None
    return token if isinstance(token, str) else None


# ---------- CSRF token for the dashboard's form posts ----------

_CSRF_SALT = "monitor-dashboard-csrf"


def csrf_token(session_id: int) -> str:
    """Bound to one dashboard session; a page on another site can't read or forge it."""
    return URLSafeTimedSerializer(
        config.settings.session_secret, salt=_CSRF_SALT
    ).dumps(session_id)


def csrf_valid(token: str | None, session_id: int) -> bool:
    if not token:
        return False
    try:
        value = URLSafeTimedSerializer(
            config.settings.session_secret, salt=_CSRF_SALT
        ).loads(token, max_age=session_cookie_max_age())
    except BadSignature:
        return False
    return isinstance(value, int) and hmac.compare_digest(str(value), str(session_id))
