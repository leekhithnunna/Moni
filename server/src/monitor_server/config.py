"""Server configuration, loaded from server/.env (see .env.example).

Other modules read `config.settings` at call time (not `from config import
settings`), so tests can swap settings without re-importing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# server/ directory (this file lives in server/src/monitor_server/config.py)
SERVER_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(SERVER_ROOT / ".env")

DEFAULT_SECRET = "change-me"
JWT_ALGORITHM = "HS256"
EVENT_SOURCES = ("window", "process", "idle", "browser", "terminal")
ROLES = ("user", "admin")


def _resolve(path_str: str) -> Path:
    """Resolve relative paths against server/, so cwd does not matter."""
    path = Path(path_str)
    return path if path.is_absolute() else (SERVER_ROOT / path).resolve()


@dataclass(frozen=True)
class Settings:
    db_path: Path
    jwt_secret: str
    jwt_expiry_hours: int
    session_secret: str
    web_host: str
    web_port: int
    db_busy_timeout_ms: int
    password_min_length: int
    ingest_max_batch: int
    events_max_limit: int
    export_max_rows: int
    ssl_certfile: Path | None  # both set = serve HTTPS directly
    ssl_keyfile: Path | None
    forwarded_allow_ips: (
        str  # proxies trusted for X-Forwarded-Proto (Caddy, cloudflared)
    )
    # Self-registration: empty = off. Set = new users may create a 'user' account
    # if they know this invite code (agent login window or /register).
    registration_code: str = ""


class TLSConfigError(ValueError):
    pass


def tls_options(s: Settings) -> dict[str, str]:
    """uvicorn ssl_* kwargs: {} for plain HTTP, or both files for HTTPS.

    Setting only one of SSL_CERTFILE/SSL_KEYFILE, or naming a missing file, is an
    error, so a typo can't silently fall back to plain HTTP.
    """
    if s.ssl_certfile is None and s.ssl_keyfile is None:
        return {}
    if s.ssl_certfile is None or s.ssl_keyfile is None:
        raise TLSConfigError("Set both SSL_CERTFILE and SSL_KEYFILE, or neither.")
    for name, path in (
        ("SSL_CERTFILE", s.ssl_certfile),
        ("SSL_KEYFILE", s.ssl_keyfile),
    ):
        if not path.is_file():
            raise TLSConfigError(f"{name} not found: {path}")
    return {"ssl_certfile": str(s.ssl_certfile), "ssl_keyfile": str(s.ssl_keyfile)}


def _optional_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip()
    return _resolve(value) if value else None


def load_settings() -> Settings:
    return Settings(
        db_path=_resolve(os.getenv("DB_PATH", "./data/monitor.db")),
        jwt_secret=os.getenv("JWT_SECRET", DEFAULT_SECRET),
        jwt_expiry_hours=int(os.getenv("JWT_EXPIRY_HOURS", "12")),
        session_secret=os.getenv("SESSION_SECRET", DEFAULT_SECRET),
        web_host=os.getenv("WEB_HOST", "127.0.0.1"),
        web_port=int(os.getenv("WEB_PORT", "8000")),
        db_busy_timeout_ms=int(os.getenv("DB_BUSY_TIMEOUT_MS", "5000")),
        password_min_length=int(os.getenv("PASSWORD_MIN_LENGTH", "8")),
        ingest_max_batch=int(os.getenv("INGEST_MAX_BATCH", "1000")),
        events_max_limit=int(os.getenv("EVENTS_MAX_LIMIT", "5000")),
        export_max_rows=int(os.getenv("EXPORT_MAX_ROWS", "100000")),
        ssl_certfile=_optional_path("SSL_CERTFILE"),
        ssl_keyfile=_optional_path("SSL_KEYFILE"),
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        registration_code=os.getenv("REGISTRATION_CODE", "").strip(),
    )


settings = load_settings()


def seed_admin_credentials() -> tuple[str, str] | None:
    """SEED_ADMIN_USERNAME + SEED_ADMIN_PASSWORD from server/.env (never in source).
    Read only by `python -m monitor_server.db`; None unless both are set."""
    username = os.getenv("SEED_ADMIN_USERNAME", "").strip()
    password = os.getenv("SEED_ADMIN_PASSWORD", "")
    if username and password:
        return username, password
    return None
