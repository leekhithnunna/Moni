"""macOS/Linux: one agent per buffer DB, and a graceful stop signal.

Mirrors windows.AgentInstance with POSIX tools: an exclusive flock on
<buffer db>.lock (released by the OS if the agent dies), the agent's PID
written inside it, and SIGTERM handled like Ctrl+C. `--stop` sends SIGTERM to
that PID, so launchd/systemd stops and the CLI behave the same way.
"""

from __future__ import annotations

import fcntl
import logging
import os
import signal
import threading
from pathlib import Path
from types import FrameType

log = logging.getLogger(__name__)


def lock_path(key: str) -> Path:
    return Path(key + ".lock")


class PosixAgentInstance:
    def __init__(self, key: str) -> None:
        self._path = lock_path(key)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._stop = threading.Event()
        self._file = open(self._path, "a+")  # noqa: SIM115 - held for the run
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.already_running = True
            return
        self.already_running = False
        self._file.seek(0)
        self._file.truncate()
        self._file.write(str(os.getpid()))
        self._file.flush()
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self._on_sigterm)

    def _on_sigterm(self, _signum: int, _frame: FrameType | None) -> None:
        self._stop.set()

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def wait_for_stop(self, seconds: float) -> bool:
        return self._stop.wait(max(0.0, seconds))

    def close(self) -> None:
        if not self.already_running:
            try:
                self._file.seek(0)
                self._file.truncate()
                fcntl.flock(self._file, fcntl.LOCK_UN)
            except OSError:
                pass
        self._file.close()


def request_stop(key: str) -> bool:
    """SIGTERM the agent holding the lock. False if none is running."""
    path = lock_path(key)
    if not path.exists():
        return False
    with open(path, "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pass  # held: an agent is running
        else:
            fcntl.flock(f, fcntl.LOCK_UN)
            return False  # nobody holds it
        f.seek(0)
        text = f.read().strip()
    if not text.isdigit():
        return False
    try:
        os.kill(int(text), signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True
