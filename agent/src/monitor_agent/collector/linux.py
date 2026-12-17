"""Linux adapter (X11 via python-xlib).

- Focused window: the root window's EWMH _NET_ACTIVE_WINDOW, its _NET_WM_NAME
  (UTF-8; WM_NAME as fallback) and _NET_WM_PID.
- Idle: the MIT-SCREEN-SAVER extension's idle time.
- Visible windows: _NET_WM_PID of every window in _NET_CLIENT_LIST.

Wayland deliberately doesn't let one program see another's windows or input, so
on a Wayland session (XDG_SESSION_TYPE=wayland, or WAYLAND_DISPLAY without an X
DISPLAY) the agent doesn't try: XWayland would only show X11 apps and give
misleading numbers. It logs a clear message and keeps logging processes and
shell history. Same when there is no display at all (SSH, a server).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

import psutil

from monitor_agent.collector.base import PlatformProviders, WindowInfo

log = logging.getLogger(__name__)

WAYLAND_HELP = (
    "This is a Wayland session: Wayland doesn't let other programs see which "
    "window is focused or when you were last active, so focus time and idle "
    "aren't recorded. Running apps and shell history are still logged. To record "
    "windows too, sign in with an X11/Xorg session (e.g. 'Ubuntu on Xorg' from the "
    "gear icon on the login screen)."
)
NO_DISPLAY_HELP = (
    "No graphical display (DISPLAY is not set): focus time and idle aren't "
    "recorded. Running apps and shell history are still logged."
)


def session_kind(env: Mapping[str, str] | None = None) -> str:
    """'wayland', 'x11' or 'none'."""
    env = os.environ if env is None else env
    session = env.get("XDG_SESSION_TYPE", "").strip().lower()
    if session == "wayland":
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    return "none"


def _process_name(pid: int | None, fallback: str) -> str:
    if pid:
        try:
            return psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return fallback or "unknown"


class X11ActiveWindowProvider:
    def __init__(self, display: Any, xlib: Any) -> None:
        self._d = display
        self._X = xlib.X
        self._errors = (xlib.error.XError,)
        self._root = display.screen().root
        atom = display.intern_atom
        self._active = atom("_NET_ACTIVE_WINDOW")
        self._clients = atom("_NET_CLIENT_LIST")
        self._name = atom("_NET_WM_NAME")
        self._utf8 = atom("UTF8_STRING")
        self._pid = atom("_NET_WM_PID")

    def _prop(self, window: Any, atom: int, kind: int | None = None) -> Any:
        prop = window.get_full_property(
            atom, self._X.AnyPropertyType if kind is None else kind
        )
        return prop.value if prop is not None else None

    def _window_pid(self, window: Any) -> int | None:
        value = self._prop(window, self._pid)
        return int(value[0]) if value is not None and len(value) else None

    def get_active_window(self) -> WindowInfo | None:
        try:
            value = self._prop(self._root, self._active)
            wid = int(value[0]) if value is not None and len(value) else 0
            if not wid:
                return None
            window = self._d.create_resource_object("window", wid)
            raw = self._prop(window, self._name, self._utf8)
            if raw is None:
                title = window.get_wm_name() or ""
            else:
                title = (
                    raw.decode("utf-8", "replace")
                    if isinstance(raw, bytes)
                    else str(raw)
                )
            pid = self._window_pid(window)
            wm_class = window.get_wm_class()
            fallback = wm_class[1] if wm_class else ""
        except self._errors as exc:  # the window closed mid-query
            log.debug("Active window lookup failed: %s", exc)
            return None
        return WindowInfo(
            app_name=_process_name(pid, fallback), title=str(title), pid=pid or 0
        )

    def visible_window_pids(self) -> set[int]:
        pids: set[int] = set()
        try:
            clients = self._prop(self._root, self._clients)
            for wid in clients if clients is not None else []:
                pid = self._window_pid(
                    self._d.create_resource_object("window", int(wid))
                )
                if pid:
                    pids.add(pid)
        except self._errors as exc:
            log.debug("Client list lookup failed: %s", exc)
        return pids


class X11IdleProvider:
    def __init__(self, display: Any) -> None:
        self._root = display.screen().root

    def idle_seconds(self) -> float:
        return self._root.screensaver_query_info().idle / 1000.0


def build_providers(env: Mapping[str, str] | None = None) -> PlatformProviders:
    kind = session_kind(env)
    if kind == "wayland":
        return PlatformProviders(name="linux-wayland", notices=[WAYLAND_HELP])
    if kind == "none":
        return PlatformProviders(name="linux-no-display", notices=[NO_DISPLAY_HELP])
    try:
        import Xlib
        import Xlib.display
        import Xlib.error
        import Xlib.X
    except ImportError as exc:
        return PlatformProviders(
            name="linux (no python-xlib)",
            notices=[
                (
                    f"python-xlib isn't installed ({exc}); focus time and idle are off. "
                    "Run: pip install -r requirements.txt."
                )
            ],
        )
    try:
        display = Xlib.display.Display()
    except (Xlib.error.DisplayError, Xlib.error.ConnectionClosedError, OSError) as exc:
        return PlatformProviders(
            name="linux-x11 (no connection)",
            notices=[f"Can't connect to the X display ({exc}). {NO_DISPLAY_HELP}"],
        )
    return providers_from(display, Xlib)


def providers_from(display: Any, xlib: Any) -> PlatformProviders:
    window = X11ActiveWindowProvider(display, xlib)
    notices: list[str] = []
    idle: Any
    if display.has_extension("MIT-SCREEN-SAVER"):
        idle = X11IdleProvider(display)
    else:
        from monitor_agent.collector.base import NoIdle

        idle = NoIdle()
        notices.append(
            "The X server has no MIT-SCREEN-SAVER extension: idle time isn't recorded."
        )
    return PlatformProviders(
        name="linux-x11",
        window=window,
        idle=idle,
        visible_window_pids=window.visible_window_pids,
        notices=notices,
    )
