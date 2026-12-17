"""Terminal activity from shell history files (Phase 4). Never live capture.

Windows PowerShell: PSReadLine appends every command to
%APPDATA%\\Microsoft\\Windows\\PowerShell\\PSReadLine\\ConsoleHost_history.txt
(Windows PowerShell 5.1 and PowerShell 7 share this file). The collector loop
calls ingest() about every SYNC_INTERVAL seconds. Each new command becomes one
source='terminal' event, with secrets redacted before it's stored.

macOS/Linux: ~/.zsh_history and ~/.bash_history (both are watched).
- zsh with EXTENDED_HISTORY writes ": <epoch>:<elapsed>;<command>"; that epoch
  becomes start_ts (extra.time = "history"). Multi-line commands end each line
  but the last with a backslash. zsh "metafies" some bytes; they are decoded.
- bash with HISTTIMEFORMAT set writes "#<epoch>" before each command; same.
- bash appends to its file only when a shell exits (unless PROMPT_COMMAND runs
  `history -a`), so commands can arrive late. Commands whose own timestamp is
  older than the start of the current tracking run are dropped: they were typed
  before recording started.

Times: PowerShell's file, and zsh/bash without timestamps, have no times. Then
start_ts is the time the agent read the command, up to one SYNC_INTERVAL late,
and extra.time = "ingested". Commands read together share a start_ts; extra.seq
keeps their order. end_ts/duration_sec are always null (point events).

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

"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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


@dataclass(frozen=True)
class Command:
    text: str
    at: datetime | None = None  # from the history file itself, if it has times


class HistorySource(Protocol):
    name: str  # also the event's app_name
    key: str  # unique id for the stored read offset

    def history_path(self) -> Path | None: ...

    def parse(self, data: bytes) -> tuple[list[Command], int]:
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

    def parse(self, data: bytes) -> tuple[list[Command], int]:
        commands: list[Command] = []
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
                commands.append(Command(command))
        return commands, consumed


# ---------- zsh / bash (macOS, Linux) ----------

_ZSH_EXTENDED = re.compile(r"^: *(\d+):(\d+);(.*)$", re.DOTALL)
_BASH_TIME = re.compile(rb"^#(\d{9,11})\r?$")
_ZSH_META = 0x83


def _epoch(value: str | bytes) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def unmetafy(raw: bytes) -> bytes:
    """zsh stores some bytes as 0x83 followed by (byte ^ 0x20); undo that."""
    if _ZSH_META not in raw:
        return raw
    out = bytearray()
    it = iter(raw)
    for b in it:
        if b == _ZSH_META:
            nxt = next(it, None)
            if nxt is not None:
                out.append(nxt ^ 0x20)
        else:
            out.append(b)
    return bytes(out)


def _complete_lines(data: bytes) -> list[tuple[bytes, int]]:
    """(line without newline, end offset) for each newline-terminated line."""
    lines: list[tuple[bytes, int]] = []
    position = 0
    for line in data.splitlines(keepends=True):
        position += len(line)
        if not line.endswith(b"\n"):
            break  # still being written
        lines.append((line.rstrip(b"\r\n"), position))
    return lines


@dataclass
class ZshHistory:
    path: Path | None = None
    name: str = "zsh"
    key: str = "zsh:history"

    def history_path(self) -> Path | None:
        if self.path is not None:
            return self.path
        histfile = os.environ.get("HISTFILE", "")
        if histfile and "zsh" in Path(histfile).name:
            return Path(histfile).expanduser()
        return Path("~/.zsh_history").expanduser()

    def parse(self, data: bytes) -> tuple[list[Command], int]:
        commands: list[Command] = []
        pending: list[str] = []
        consumed = 0
        for raw, end in _complete_lines(data):
            text = unmetafy(raw).decode("utf-8", "replace")
            if text.endswith("\\"):  # zsh: the command continues on the next line
                pending.append(text[:-1])
                continue
            pending.append(text)
            entry = "\n".join(pending)
            pending = []
            consumed = end
            match = _ZSH_EXTENDED.match(entry)
            at = None
            if match:
                at, entry = _epoch(match.group(1)), match.group(3)
            entry = entry.strip()
            if entry:
                commands.append(Command(entry, at))
        return commands, consumed


@dataclass
class BashHistory:
    path: Path | None = None
    name: str = "bash"
    key: str = "bash:history"

    def history_path(self) -> Path | None:
        if self.path is not None:
            return self.path
        histfile = os.environ.get("HISTFILE", "")
        if histfile and "bash" in Path(histfile).name:
            return Path(histfile).expanduser()
        return Path("~/.bash_history").expanduser()

    def parse(self, data: bytes) -> tuple[list[Command], int]:
        commands: list[Command] = []
        consumed = 0
        stamp: datetime | None = None
        for raw, end in _complete_lines(data):
            match = _BASH_TIME.match(raw)
            if match:
                stamp = _epoch(match.group(1))
                continue  # the command it belongs to is on the next line
            consumed = end
            text = raw.decode("utf-8", "replace").strip()
            if text:
                commands.append(Command(text, stamp))
            stamp = None
        return commands, consumed


def default_sources(platform: str | None = None) -> list[HistorySource]:
    """The histories this platform has. TERMINAL_HISTORY_PATH replaces the
    default file of the platform's main shell (PowerShell, or $SHELL)."""
    platform = platform or sys.platform
    override = settings.terminal_history_path
    if platform == "win32":
        return [PowerShellHistory()]
    shell = Path(os.environ.get("SHELL", "")).name
    if override is not None:
        return [BashHistory(override) if shell == "bash" else ZshHistory(override)]
    # zsh first: the default shell on macOS (and common on Linux).
    return [ZshHistory(), BashHistory()]


def default_source() -> HistorySource | None:
    """The main history of this platform (kept for callers that want one)."""
    sources = default_sources()
    return sources[0] if sources else None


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
    command: Command, source: HistorySource, read_at: datetime, seq: int
) -> dict[str, Any]:
    at = command.at if command.at is not None else read_at
    return {
        "source": "terminal",
        "app_name": source.name,
        "title": (redact(command.text) or "")[:_MAX_COMMAND_CHARS],
        "extra": {
            "shell": source.name,
            "time": "history" if command.at is not None else "ingested",
            "seq": seq,
        },
        "start_ts": at.isoformat(timespec="seconds"),
        "end_ts": None,
        "duration_sec": None,
    }


_CLOCK_SLACK = timedelta(seconds=5)


def _typed_while_tracking(
    commands: list[Command], since: str | None, now: datetime
) -> list[Command]:
    """Drop commands whose own timestamp predates this tracking run, and pull
    future timestamps (clock skew) back to now."""
    start = datetime.fromisoformat(since) if since else None
    kept: list[Command] = []
    for cmd in commands:
        if cmd.at is not None:
            if start is not None and cmd.at < start - _CLOCK_SLACK:
                continue
            if cmd.at > now:
                cmd = Command(cmd.text, now)
        kept.append(cmd)
    return kept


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
                    state.source,
                    state.path,
                    state.offset,
                    state.tail_hash,
                    False,
                    state.since,
                ),
                db_path,
            )
        return 0

    path = source.history_path()
    if path is None or not path.exists():
        return 0
    data = path.read_bytes()

    at = now or datetime.now(UTC)
    if state is None or not state.active or state.path != str(path):
        # Recording (re)starts: only commands typed from now on count.
        end = _complete_end(data)
        buffer.save_ingest_offset(
            buffer.IngestOffset(
                source.key,
                str(path),
                end,
                _tail_hash(data, end),
                True,
                at.isoformat(timespec="seconds"),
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
    kept = _typed_while_tracking(commands, state.since, at)
    payloads = [_event(cmd, source, at, seq) for seq, cmd in enumerate(kept)]
    buffer.add_events_and_offset(
        payloads,
        decision.owner,
        buffer.IngestOffset(
            source.key,
            str(path),
            new_offset,
            _tail_hash(data, new_offset),
            True,
            state.since,
        ),
        db_path,
    )
    if len(kept) < len(commands):
        log.info(
            "Skipped %d command(s) typed before recording started.",
            len(commands) - len(kept),
        )
    if payloads:
        log.info("Queued %d terminal command(s).", len(payloads))
    return len(payloads)
