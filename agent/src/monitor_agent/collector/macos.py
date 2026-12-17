"""macOS adapter (pyobjc: AppKit + Quartz).

- Focused app: NSWorkspace.frontmostApplication() (needs no permission).
- Its window title: the front-most on-screen, normal-layer window of that app in
  Quartz CGWindowListCopyWindowInfo. Since macOS 10.15, window titles of other
  apps are only included with **Screen Recording** permission (System Settings >
  Privacy & Security > Screen Recording). Without it the agent still records
  which app is in focus, with an empty title, and says how to grant it. This
  adapter never captures the screen; the permission is only what macOS requires
  for reading window titles. Accessibility permission is not used.
- Idle: CGEventSourceSecondsSinceLastEventType (no permission needed).
- Visible windows (process events' has_visible_window): owner PIDs of on-screen
  normal-layer windows (no permission needed).
"""

from __future__ import annotations

import logging
from typing import Any

import psutil

from monitor_agent.collector.base import PlatformProviders, WindowInfo

log = logging.getLogger(__name__)

SCREEN_RECORDING_HELP = (
    "macOS hides other apps' window titles until you allow it: System Settings > "
    "Privacy & Security > Screen Recording > turn on the app that runs the agent "
    "(Terminal, iTerm, or Python for the background agent), then restart the "
    "agent. Until then, focus time is recorded per app with empty titles. "
    "Nothing is ever captured from the screen."
)
_NORMAL_LAYER = 0


def _process_name(pid: int, fallback: str) -> str:
    """psutil's name, so window and process events use the same app name."""
    try:
        return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return fallback or "unknown"


class MacActiveWindowProvider:
    def __init__(self, appkit: Any, quartz: Any) -> None:
        self._appkit = appkit
        self._quartz = quartz

    def _window_list(self) -> list[Any]:
        q = self._quartz
        options = (
            q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        )
        return list(q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or [])

    def get_active_window(self) -> WindowInfo | None:
        app = self._appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        name = _process_name(pid, str(app.localizedName() or ""))
        q = self._quartz
        title = ""
        for win in self._window_list():  # front to back
            if (
                win.get(q.kCGWindowOwnerPID) == pid
                and win.get(q.kCGWindowLayer) == _NORMAL_LAYER
            ):
                title = str(win.get(q.kCGWindowName) or "")
                break
        return WindowInfo(app_name=name, title=title, pid=pid)

    def visible_window_pids(self) -> set[int]:
        q = self._quartz
        return {
            int(win[q.kCGWindowOwnerPID])
            for win in self._window_list()
            if win.get(q.kCGWindowLayer) == _NORMAL_LAYER and q.kCGWindowOwnerPID in win
        }


class MacIdleProvider:
    def __init__(self, quartz: Any) -> None:
        self._quartz = quartz

    def idle_seconds(self) -> float:
        q = self._quartz
        return float(
            q.CGEventSourceSecondsSinceLastEventType(
                q.kCGEventSourceStateCombinedSessionState, q.kCGAnyInputEventType
            )
        )


def has_screen_recording(quartz: Any) -> bool:
    """CGPreflightScreenCaptureAccess (macOS 11+) checks without prompting."""
    preflight = getattr(quartz, "CGPreflightScreenCaptureAccess", None)
    if preflight is None:
        return True  # macOS 10.14 or older: titles are readable without it
    return bool(preflight())


def build_providers() -> PlatformProviders:
    try:
        import AppKit
        import Quartz
    except ImportError as exc:
        return PlatformProviders(
            name="macos (no pyobjc)",
            notices=[
                (
                    f"pyobjc isn't installed ({exc}); active window and idle are off. "
                    "Run: pip install -r requirements.txt. Logging processes and shell "
                    "history only."
                )
            ],
        )
    return providers_from(AppKit, Quartz)


def providers_from(appkit: Any, quartz: Any) -> PlatformProviders:
    window = MacActiveWindowProvider(appkit, quartz)
    notices = []
    if not has_screen_recording(quartz):
        notices.append(SCREEN_RECORDING_HELP)
    return PlatformProviders(
        name="macos",
        window=window,
        idle=MacIdleProvider(quartz),
        visible_window_pids=window.visible_window_pids,
        notices=notices,
    )
