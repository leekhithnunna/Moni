"""Provider protocols + the platform factory. OS-specific code implements these
in adapter modules (collector/windows.py + idle.py, collector/macos.py,
collector/linux.py; processes.py is psutil, cross-platform), so the loop itself
is platform-neutral and testable with fakes.

make_providers() picks the adapter by sys.platform at runtime. An adapter that
can't read the focused window (macOS without Screen Recording permission,
Linux on Wayland, missing libraries) degrades instead of failing: it returns
what it can, plus a notice for the log, and process + shell-history logging
carry on.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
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


# ---------- fallbacks + factory ----------


class NoActiveWindow:
    """Used when this session can't tell which window is focused."""

    def get_active_window(self) -> WindowInfo | None:
        return None


class NoIdle:
    """Used when idle time can't be read: the user always counts as active."""

    def idle_seconds(self) -> float:
        return 0.0


def _no_visible_pids() -> set[int]:
    return set()


@dataclass
class PlatformProviders:
    """What one OS adapter offers. `name` says which path was taken
    (windows, macos, linux-x11, linux-wayland, ...)."""

    name: str
    window: ActiveWindowProvider = field(default_factory=NoActiveWindow)
    idle: IdleProvider = field(default_factory=NoIdle)
    visible_window_pids: Callable[[], set[int]] = _no_visible_pids
    notices: list[str] = field(default_factory=list)  # logged once at startup

    @property
    def degraded(self) -> bool:
        return isinstance(self.window, NoActiveWindow)


def make_providers(platform: str | None = None) -> PlatformProviders:
    """The adapter for this OS (imported lazily: each needs its own libraries)."""
    platform = platform or sys.platform
    if platform == "win32":
        from monitor_agent.collector import windows

        return windows.build_providers()
    if platform == "darwin":
        from monitor_agent.collector import macos

        return macos.build_providers()
    if platform.startswith("linux"):
        from monitor_agent.collector import linux

        return linux.build_providers()
    return PlatformProviders(
        name=f"unsupported ({platform})",
        notices=[
            (
                f"No active-window support on {platform}: logging processes and shell "
                "history only."
            )
        ],
    )


# ---------- one agent per buffer DB + graceful stop ----------


class AgentInstance(Protocol):
    already_running: bool

    def stop_requested(self) -> bool: ...

    def wait_for_stop(self, seconds: float) -> bool: ...

    def close(self) -> None: ...


def agent_instance(key: str, platform: str | None = None) -> AgentInstance:
    if (platform or sys.platform) == "win32":
        from monitor_agent.collector.windows import AgentInstance as WinInstance

        return WinInstance(key)
    from monitor_agent.collector.posix import PosixAgentInstance

    return PosixAgentInstance(key)


def request_stop(key: str, platform: str | None = None) -> bool:
    if (platform or sys.platform) == "win32":
        from monitor_agent.collector.windows import request_stop as win_stop

        return win_stop(key)
    from monitor_agent.collector.posix import request_stop as posix_stop

    return posix_stop(key)
