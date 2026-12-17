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
    )


settings = load_settings()
