"""Terminal activity from shell history files (Phase 4). Never live capture.

Windows PowerShell: PSReadLine appends every command to
%APPDATA%\\Microsoft\\Windows\\PowerShell\\PSReadLine\\ConsoleHost_history.txt
(Windows PowerShell 5.1 and PowerShell 7 share this file). The collector loop
calls ingest() about every SYNC_INTERVAL seconds. Each new command becomes one
source='terminal' event, with secrets redacted before it's stored.

LIMITATION: the history file has no timestamps. start_ts is the time the agent
read the command, so it can be up to one SYNC_INTERVAL later than when it was
typed. Commands read together share a start_ts; extra.seq keeps their order.
end_ts/duration_sec are always null (point events). extra.time = "ingested"
marks this on every event.

Reading rules (no duplicates, nothing from outside a recording session):
- A per-file byte offset is kept in the buffer DB (ingest_offsets), and only
  complete lines after it are read. Events and the new offset are saved in one
  transaction.
- Nothing typed while not recording is ever stored: the first run, the first
  read after a logout, and the first read after TERMINAL_LOGGING was off all
  start at the current end of the file. While off or logged out, the file isn't
  read at all.
- If the file was rewritten (PSReadLine trimming old entries), the old position
  is found again by a hash of the bytes before it. If that fails, reading skips
  to the end: a few missed commands rather than duplicates.
- Multi-line commands (lines ending in a backtick) are joined, and a command
  isn't read until its last line has been written.

bash/zsh (macOS/Linux agents) are stubs for later.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from monitor_agent import buffer
from monitor_agent.config import settings
from monitor_agent.gate import RecordingDecision
from monitor_agent.redact import redact

log = logging.getLogger(__name__)

_TAIL_BYTES = 64  # bytes before the offset that identify our place in the file
_MAX_COMMAND_CHARS = 2048
_CONTINUATION = (
    b"`"  # PSReadLine ends every line but the last of a multi-line command with it
)


class HistorySource(Protocol):
    name: str  # also the event's app_name
    key: str  # unique id for the stored read offset

    def history_path(self) -> Path | None: ...

    def parse(self, data: bytes) -> tuple[list[str], int]:
        """(commands, bytes consumed): only complete commands are consumed."""
        ...


# ---------- PowerShell ----------


def default_powershell_history() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return (
        Path(appdata)
        / "Microsoft/Windows/PowerShell/PSReadLine/ConsoleHost_history.txt"
    )


@dataclass
class PowerShellHistory:
    path: Path | None = None
    name: str = "powershell"
    key: str = "powershell:psreadline"

    def history_path(self) -> Path | None:
        return (
            self.path or settings.terminal_history_path or default_powershell_history()
        )

    def parse(self, data: bytes) -> tuple[list[str], int]:
        commands: list[str] = []
        pending: list[str] = []
        consumed = 0
        position = 0
        for line in data.splitlines(keepends=True):
            position += len(line)
            if not line.endswith(b"\n"):
                break  # still being written
            text = line.rstrip(b"\r\n")
            if text.endswith(_CONTINUATION):
                pending.append(text[:-1].decode("utf-8", "replace"))
                continue
            pending.append(text.decode("utf-8", "replace"))
            command = "\n".join(pending).strip()
            pending = []
            consumed = position
            if command:
                commands.append(command)
        return commands, consumed


# ---------- bash / zsh (stubs) ----------


@dataclass
class _UnimplementedHistory:
    """Placeholder for non-Windows agents; records nothing until implemented."""

    name: str
    key: str
    default: str

    def history_path(self) -> Path | None:
        return Path(self.default).expanduser()

    def parse(self, data: bytes) -> tuple[list[str], int]:
        raise NotImplementedError(f"{self.name} history parsing isn't implemented yet")


def bash_history() -> _UnimplementedHistory:
    # TODO(phase 4+): plain lines; with HISTTIMEFORMAT, "#<epoch>" lines carry real times.
    return _UnimplementedHistory("bash", "bash:history", "~/.bash_history")


def zsh_history() -> _UnimplementedHistory:
    # TODO(phase 4+): EXTENDED_HISTORY lines look like ": <epoch>:<elapsed>;<command>".
    return _UnimplementedHistory("zsh", "zsh:history", "~/.zsh_history")


def default_source() -> HistorySource | None:
    """The history this platform supports, or None."""
    if sys.platform == "win32":
        return PowerShellHistory()
    log.info(
        "Terminal history isn't implemented on %s yet (bash/zsh are stubs).",
        sys.platform,
    )
    return None


# ---------- ingest ----------


def _tail_hash(data: bytes, offset: int) -> str:
    return hashlib.sha256(data[max(0, offset - _TAIL_BYTES) : offset]).hexdigest()


def _line_starts(data: bytes) -> list[int]:
    starts = [0]
    index = data.find(b"\n")
    while index != -1:
        starts.append(index + 1)
        index = data.find(b"\n", index + 1)
    return starts


def _resume_position(state: buffer.IngestOffset, data: bytes) -> int:
    """Where reading continues. Normally the stored offset; if the file was
    rewritten, the last line boundary whose preceding bytes still match."""
    if state.offset <= len(data) and _tail_hash(data, state.offset) == state.tail_hash:
        return state.offset
    for start in reversed(_line_starts(data)):
        if start and _tail_hash(data, start) == state.tail_hash:
            log.info("History file was rewritten; found the last read position again.")
            return start
    log.warning("History file was replaced; continuing from its end (no duplicates).")
    return _complete_end(data)


def _complete_end(data: bytes) -> int:
    return data.rfind(b"\n") + 1


def _event(
    command: str, source: HistorySource, at: datetime, seq: int
) -> dict[str, Any]:
    return {
        "source": "terminal",
        "app_name": source.name,
        "title": (redact(command) or "")[:_MAX_COMMAND_CHARS],
        "extra": {"shell": source.name, "time": "ingested", "seq": seq},
        "start_ts": at.isoformat(timespec="seconds"),
        "end_ts": None,
        "duration_sec": None,
    }


def ingest(
    source: HistorySource | None,
    decision: RecordingDecision,
    enabled: bool | None = None,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Queue new commands as terminal events. Returns how many were queued."""
    if source is None:
        return 0
    enabled = settings.terminal_logging if enabled is None else enabled
    state = buffer.get_ingest_offset(source.key, db_path)

    if not (enabled and decision.record):
        # Off or logged out: don't read the file; just remember we were paused.
        if state is not None and state.active:
            buffer.save_ingest_offset(
                buffer.IngestOffset(
                    state.source, state.path, state.offset, state.tail_hash, False
                ),
                db_path,
            )
        return 0

    path = source.history_path()
    if path is None or not path.exists():
        return 0
    data = path.read_bytes()

    if state is None or not state.active or state.path != str(path):
        # Recording (re)starts: only commands typed from now on count.
        end = _complete_end(data)
        buffer.save_ingest_offset(
            buffer.IngestOffset(
                source.key, str(path), end, _tail_hash(data, end), True
            ),
            db_path,
        )
        log.info("Terminal history: tracking new commands from now on.")
        return 0

    start = _resume_position(state, data)
    commands, consumed = source.parse(data[start:])
    if consumed == 0 and start == state.offset:
        return 0
    new_offset = start + consumed
    at = now or datetime.now(UTC)
    payloads = [_event(cmd, source, at, seq) for seq, cmd in enumerate(commands)]
    buffer.add_events_and_offset(
        payloads,
        decision.owner,
        buffer.IngestOffset(
            source.key, str(path), new_offset, _tail_hash(data, new_offset), True
        ),
        db_path,
    )
    if payloads:
        log.info("Queued %d terminal command(s).", len(payloads))
    return len(payloads)
