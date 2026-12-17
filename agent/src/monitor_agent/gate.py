"""The recording gate: may anything be recorded right now, and for whom?

Shared by the collector loop and the browser native host, so both obey the
same rule (CLAUDE.md rules 2-3): consent AND a valid login AND not paused, or
nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from monitor_agent import auth, buffer, consent


@dataclass(frozen=True)
class RecordingDecision:
    record: bool
    owner: str | None  # username events belong to; None = local test data


def decide_recording(
    force: bool = False, db_path: Path | None = None
) -> RecordingDecision:
    """Record only with consent AND a valid login (or --force for local testing).

    --force still requires consent. Its events have no owner unless someone is
    also logged in, so they are never uploaded. Paused (tray) = nothing at all.
    """
    if not consent.has_consented(db_path):
        return RecordingDecision(False, None)
    if buffer.is_paused(db_path):
        return RecordingDecision(False, None)
    session = auth.current_session(db_path)
    if session is not None:
        return RecordingDecision(True, session[0])
    return RecordingDecision(force, None)
