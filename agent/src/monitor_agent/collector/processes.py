"""Running-process snapshots via psutil (cross-platform).

Only processes owned by the logged-in OS user are reported. System services
are noise, and recording other OS accounts' processes would go beyond the
person who consented.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import psutil

from monitor_agent.collector.base import ProcessInfo

log = logging.getLogger(__name__)


class PsutilProcessProvider:
    def __init__(
        self, visible_window_pids: Callable[[], set[int]] | None = None
    ) -> None:
        """visible_window_pids: OS adapter listing PIDs that own a visible window
        (collector/windows.py on Windows). Without it, nothing is flagged visible."""
        self._visible_window_pids = visible_window_pids or set
        self._me = psutil.Process().username()
        # (pid, create_time) -> owned by me? Username lookups are slow on
        # Windows, so each process is checked once.
        self._owned: dict[tuple[int, float], bool] = {}
        # The first scan checks every process's owner (seconds on Windows); do
        # it now so the first poll is fast. Later scans take milliseconds.
        log.info("Scanning running processes...")
        self.running_processes()

    def _is_mine(self, proc: psutil.Process, key: tuple[int, float]) -> bool:
        cached = self._owned.get(key)
        if cached is not None:
            return cached
        try:
            mine = proc.username() == self._me
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            mine = False
        self._owned[key] = mine
        return mine

    def running_processes(self) -> list[ProcessInfo]:
        result: list[ProcessInfo] = []
        seen: set[tuple[int, float]] = set()
        visible = self._visible_window_pids()
        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            info = proc.info
            if info["create_time"] is None or not info["name"]:
                continue  # access denied: not ours
            key = (info["pid"], info["create_time"])
            seen.add(key)
            if self._is_mine(proc, key):
                result.append(
                    ProcessInfo(
                        pid=info["pid"],
                        name=info["name"],
                        has_visible_window=info["pid"] in visible,
                    )
                )
        # Forget processes that have exited.
        self._owned = {k: v for k, v in self._owned.items() if k in seen}
        return result
