"""Agent configuration, loaded from agent/.env (see .env.example)."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# agent/ directory (this file lives in agent/src/monitor_agent/config.py)
AGENT_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(AGENT_ROOT / ".env")


def _resolve(path_str: str) -> Path:
    """Resolve relative paths against agent/, so cwd does not matter."""
    path = Path(path_str)
    return path if path.is_absolute() else (AGENT_ROOT / path).resolve()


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


def load_settings() -> Settings:
    return Settings(
        server_url=os.getenv("MONITOR_SERVER_URL", "http://127.0.0.1:8000").rstrip("/"),
        poll_interval=float(os.getenv("POLL_INTERVAL", "2")),
        idle_threshold=int(os.getenv("IDLE_THRESHOLD", "60")),
        sync_interval=int(os.getenv("SYNC_INTERVAL", "15")),
        token_store=_resolve(os.getenv("TOKEN_STORE", "./data/agent_state.db")),
        backup_dir=_resolve(os.getenv("BACKUP_DIR", "./data/backups")),
        backup_keep=int(os.getenv("BACKUP_KEEP", "10")),
        db_busy_timeout_ms=int(os.getenv("DB_BUSY_TIMEOUT_MS", "5000")),
        report_limit=int(os.getenv("REPORT_LIMIT", "25")),
        device_name=os.getenv("DEVICE_NAME", "").strip() or socket.gethostname(),
        http_timeout=float(os.getenv("HTTP_TIMEOUT", "10")),
        sync_batch_size=int(os.getenv("SYNC_BATCH_SIZE", "500")),
        browser_min_event_sec=float(os.getenv("BROWSER_MIN_EVENT_SEC", "1")),
        native_host_log=_resolve(
            os.getenv("NATIVE_HOST_LOG", "./data/logs/native_host.log")
        ),
        terminal_logging=_flag(os.getenv("TERMINAL_LOGGING", "on")),
        terminal_history_path=(
            Path(os.environ["TERMINAL_HISTORY_PATH"]).expanduser()
            if os.getenv("TERMINAL_HISTORY_PATH", "").strip()
            else None
        ),
        ca_file=(
            _resolve(os.environ["MONITOR_CA_FILE"].strip())
            if os.getenv("MONITOR_CA_FILE", "").strip()
            else None
        ),
        agent_log=_resolve(os.getenv("AGENT_LOG", "./data/logs/agent.log")),
    )


settings = load_settings()
