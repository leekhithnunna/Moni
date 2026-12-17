"""Windows active-window adapter (pywin32 + psutil)."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

import psutil
import pywintypes
import win32con
import win32gui
import win32process

from monitor_agent.collector.base import WindowInfo

log = logging.getLogger(__name__)

# UWP apps (Settings, Calculator, ...) are hosted in this frame process; the
# real app owns a child window.
_UWP_HOST = "applicationframehost.exe"
_UNKNOWN_APP = "unknown"


def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return _UNKNOWN_APP


def _uwp_child_pid(hwnd: int, host_pid: int) -> int | None:
    """PID of the first child window owned by a process other than the UWP host."""
    found: list[int] = []

    def _visit(child: int, _extra: object) -> bool:
        _, child_pid = win32process.GetWindowThreadProcessId(child)
        if child_pid != host_pid and not found:
            found.append(child_pid)
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _visit, None)
    except pywintypes.error:
        return None
    return found[0] if found else None


class WindowsActiveWindowProvider:
    """GetForegroundWindow -> GetWindowText -> hwnd -> pid -> process name."""

    def get_active_window(self) -> WindowInfo | None:
        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return None
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except pywintypes.error as exc:
            log.debug("Foreground window lookup failed: %s", exc)
            return None
        if pid <= 0:
            return None

        name = _process_name(pid)
        if name.lower() == _UWP_HOST:
            child_pid = _uwp_child_pid(hwnd, pid)
            if child_pid:
                pid, name = child_pid, _process_name(child_pid)
        return WindowInfo(app_name=name, title=title, pid=pid)


# ---------- visible top-level windows (for process events) ----------

_DWMWA_CLOAKED = 14  # hidden by the shell, e.g. suspended Store apps


def _is_cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD(0)
    try:
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(_DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
    except OSError:
        return False
    return result == 0 and cloaked.value != 0


def _is_app_window(hwnd: int) -> bool:
    """A window a person would see in the taskbar/Alt+Tab, roughly."""
    if not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowText(hwnd):
        return False
    if win32gui.GetWindow(hwnd, win32con.GW_OWNER):
        return False  # dialogs/popups owned by another window
    if win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW:
        return False
    return not _is_cloaked(hwnd)


def visible_window_pids() -> set[int]:
    """PIDs owning at least one visible, titled, top-level app window."""
    pids: set[int] = set()

    def _visit(hwnd: int, _extra: object) -> bool:
        try:
            if _is_app_window(hwnd):
                pids.add(win32process.GetWindowThreadProcessId(hwnd)[1])
        except pywintypes.error:
            pass  # window vanished mid-enumeration
        return True

    try:
        win32gui.EnumWindows(_visit, None)
    except pywintypes.error as exc:
        log.debug("EnumWindows failed: %s", exc)
    return pids
