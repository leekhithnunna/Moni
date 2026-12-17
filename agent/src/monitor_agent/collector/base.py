"""Provider protocols. OS-specific code implements these in adapter modules
(collector/windows.py, collector/idle.py, collector/processes.py), so the loop
itself is platform-neutral and testable with fakes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class WindowInfo:
    app_name: str  # process image name, e.g. "chrome.exe"
    title: str
    pid: int


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str
    has_visible_window: bool = False  # owns a visible top-level window right now


class ActiveWindowProvider(Protocol):
    def get_active_window(self) -> WindowInfo | None:
        """The window in focus right now, or None (no window / desktop / lock screen)."""
        ...


class IdleProvider(Protocol):
    def idle_seconds(self) -> float:
        """Seconds since the last keyboard or mouse input."""
        ...


class ProcessProvider(Protocol):
    def running_processes(self) -> list[ProcessInfo]:
        """Processes currently running (the implementation decides which to include)."""
        ...
