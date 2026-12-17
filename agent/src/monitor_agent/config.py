"""Agent configuration, loaded from .env (see .env.example).

From a source checkout .env and data/ live in agent/ (as always). In a frozen
executable they live in the per-user app folder (see runtime.app_dir).
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass, fields
from pathlib import Path

from dotenv import load_dotenv

from monitor_agent import runtime

# Code root: the repo's agent/ folder, or the unpacked bundle when frozen
# (holds bundled files such as scripts/).
AGENT_ROOT = runtime.package_root()
# .env + relative paths (data/, logs, backups): agent/ or the per-user app folder.
BASE_DIR = runtime.base_dir()
ENV_FILE = BASE_DIR / ".env"
SERVER_URL_KEY = "MONITOR_SERVER_URL"
DEFAULT_SERVER_URL = "http://127.0.0.1:8000"

load_dotenv(ENV_FILE)


def _resolve(path_str: str, base: Path | None = None) -> Path:
    """Resolve relative paths against BASE_DIR, so cwd does not matter."""
    path = Path(path_str).expanduser()
    return path if path.is_absolute() else ((base or BASE_DIR) / path).resolve()


@dataclass(frozen=True)
class Settings:
    server_url: str
    poll_interval: float
    idle_threshold: int
    sync_interval: int
    token_store: Path  # local SQLite: buffer + agent_state
    backup_dir: Path
    backup_keep: int
    db_busy_timeout_ms: int
    report_limit: int
    device_name: str
    http_timeout: float
    sync_batch_size: int
    browser_min_event_sec: float
    native_host_log: Path
    terminal_logging: bool
    terminal_history_path: Path | None  # None = the platform default
    ca_file: (
        Path | None
    )  # extra CA to trust (self-signed LAN server); None = system CAs
    agent_log: Path  # where --background mode logs (no console there)


def _flag(value: str) -> bool:
    """on/off switches: on, true, yes, 1 -> True; off, false, no, 0, empty -> False."""
    normalized = value.strip().lower()
    if normalized in ("1", "on", "true", "yes"):
        return True
    if normalized in ("0", "off", "false", "no", ""):
        return False
    raise ValueError(f"Expected on/off, got {value!r}")


def load_settings(base: Path | None = None) -> Settings:
    base = base or BASE_DIR

    def resolve(path_str: str) -> Path:
        return _resolve(path_str, base)

    return Settings(
        server_url=os.getenv(SERVER_URL_KEY, DEFAULT_SERVER_URL).rstrip("/"),
        poll_interval=float(os.getenv("POLL_INTERVAL", "2")),
        idle_threshold=int(os.getenv("IDLE_THRESHOLD", "60")),
        sync_interval=int(os.getenv("SYNC_INTERVAL", "15")),
        token_store=resolve(os.getenv("TOKEN_STORE", "./data/agent_state.db")),
        backup_dir=resolve(os.getenv("BACKUP_DIR", "./data/backups")),
        backup_keep=int(os.getenv("BACKUP_KEEP", "10")),
        db_busy_timeout_ms=int(os.getenv("DB_BUSY_TIMEOUT_MS", "5000")),
        report_limit=int(os.getenv("REPORT_LIMIT", "25")),
        device_name=os.getenv("DEVICE_NAME", "").strip() or socket.gethostname(),
        http_timeout=float(os.getenv("HTTP_TIMEOUT", "10")),
        sync_batch_size=int(os.getenv("SYNC_BATCH_SIZE", "500")),
        browser_min_event_sec=float(os.getenv("BROWSER_MIN_EVENT_SEC", "1")),
        native_host_log=resolve(
            os.getenv("NATIVE_HOST_LOG", "./data/logs/native_host.log")
        ),
        terminal_logging=_flag(os.getenv("TERMINAL_LOGGING", "on")),
        terminal_history_path=(
            Path(os.environ["TERMINAL_HISTORY_PATH"]).expanduser()
            if os.getenv("TERMINAL_HISTORY_PATH", "").strip()
            else None
        ),
        ca_file=(
            resolve(os.environ["MONITOR_CA_FILE"].strip())
            if os.getenv("MONITOR_CA_FILE", "").strip()
            else None
        ),
        agent_log=resolve(os.getenv("AGENT_LOG", "./data/logs/agent.log")),
    )


settings = load_settings()


def server_url_configured() -> bool:
    """True once MONITOR_SERVER_URL is set (in .env or the environment)."""
    return bool(os.getenv(SERVER_URL_KEY, "").strip())


def reload() -> Settings:
    """Re-read .env after `configure` wrote it. Updates the shared settings object
    in place, because modules hold it via `from monitor_agent.config import settings`.
    """
    load_dotenv(ENV_FILE, override=True)
    fresh = load_settings()
    for f in fields(Settings):
        object.__setattr__(settings, f.name, getattr(fresh, f.name))
    return settings
