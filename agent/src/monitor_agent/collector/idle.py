"""Idle detection on Windows: time since the last keyboard/mouse input.

The loop compares this with IDLE_THRESHOLD; past it, the current focus event is
closed at the moment input stopped and an 'idle' gap is logged until input
resumes (see collector/loop.py).
"""

from __future__ import annotations

import win32api

_TICK_WRAP = 0xFFFFFFFF  # GetTickCount is a 32-bit millisecond counter (~49.7 days)


class WindowsIdleProvider:
    def idle_seconds(self) -> float:
        last_input_ms = win32api.GetLastInputInfo()
        now_ms = win32api.GetTickCount()
        return ((now_ms - last_input_ms) & _TICK_WRAP) / 1000.0
