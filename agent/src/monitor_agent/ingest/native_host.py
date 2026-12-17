"""Browser native-messaging host (Phase 3).

The browser extensions (extension/chromium for Chrome/Edge/Brave,
extension/firefox for Firefox) launch this process through
runtime.connectNative("com.monitor.agent") and send one message per active-tab
change, in the same shape for every browser:

    {"browser": "chrome", "url": "https://...", "title": "...", "ts": 1734420000000}

url = null means no tab of this browser is in focus (another app is focused, or
the window was closed or minimised). Each browser runs its own host process.
Every host writes source='browser' events into the same agent buffer DB as the
collector loop (WAL + busy_timeout make concurrent writers safe).

Wire format (stdio): a 4-byte little-endian length, then that many bytes of
UTF-8 JSON. stdout belongs to that protocol, so this module never prints. It
logs to NATIVE_HOST_LOG, and never logs URLs or titles.

Events are written once, when they close, like window events. A tab event
closes when:
- another tab becomes active, or the same tab's URL or title changes;
- the browser loses focus;
- the user goes idle (it ends when input stopped);
- the agent logs out or the login changes;
- the browser closes the connection.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from typing import Any, BinaryIO, Protocol

import psutil

from monitor_agent import buffer
from monitor_agent.config import settings
from monitor_agent.gate import RecordingDecision, decide_recording
from monitor_agent.redact import redact, redact_url

log = logging.getLogger(__name__)

HOST_NAME = "com.monitor.agent"
MAX_MESSAGE_BYTES = 1024 * 1024  # anything larger is not a tab update
_MAX_TITLE_CHARS = 1024
_MAX_CLOCK_SKEW = timedelta(seconds=60)
# Process names (lower-case) of browser main processes on Windows, macOS, Linux.
_KNOWN_BROWSERS = {
    "chrome.exe": "chrome",
    "msedge.exe": "edge",
    "brave.exe": "brave",
    "firefox.exe": "firefox",
    "google chrome": "chrome",
    "chrome": "chrome",
    "microsoft edge": "edge",
    "msedge": "edge",
    "brave browser": "brave",
    "brave": "brave",
    "chromium": "chromium",
    "chromium-browser": "chromium",
    "firefox": "firefox",
    "firefox-bin": "firefox",
}
_BROWSER_NAMES = set(_KNOWN_BROWSERS.values()) | {"chromium"}

Clock = Callable[[], datetime]


class ProtocolError(Exception):
    pass


# ---------- stdio protocol ----------


def read_message(stream: BinaryIO) -> dict[str, Any] | None:
    """Next message, or None at end of input (the browser closed the port)."""
    header = stream.read(4)
    if not header:
        return None
    if len(header) < 4:
        raise ProtocolError("truncated length header")
    (length,) = struct.unpack("<I", header)
    if length > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message too large ({length} bytes)")
    body = stream.read(length)
    if len(body) < length:
        raise ProtocolError("truncated message body")
    message = json.loads(body.decode("utf-8"))
    if not isinstance(message, dict):
        raise ProtocolError("message is not a JSON object")
    return message


def encode_message(message: dict[str, Any]) -> bytes:
    """Frame a message the way Chrome does (used by tests and diagnostics)."""
    body = json.dumps(message).encode("utf-8")
    return struct.pack("<I", len(body)) + body


# ---------- tab model ----------


@dataclass(frozen=True)
class Tab:
    browser: str
    url: str  # already reduced by redact_url
    domain: str
    title: str  # already redacted


def tab_from_message(message: dict[str, Any], browser: str) -> Tab | None:
    """A sanitised Tab, or None for "nothing of this browser is in focus"."""
    safe = redact_url(
        message.get("url") if isinstance(message.get("url"), str) else None
    )
    if safe is None:
        return None
    raw_title = message.get("title") if isinstance(message.get("title"), str) else ""
    title = (redact(raw_title) or "")[:_MAX_TITLE_CHARS]
    return Tab(browser=browser, url=safe.url, domain=safe.domain, title=title)


def message_time(message: dict[str, Any], now: datetime) -> datetime:
    """The extension's timestamp if it's plausible, else now."""
    ts = message.get("ts")
    if isinstance(ts, int | float):
        when = datetime.fromtimestamp(ts / 1000, tz=UTC)
        if abs(when - now) <= _MAX_CLOCK_SKEW:
            return when
    return now


class IdleProvider(Protocol):
    def idle_seconds(self) -> float: ...


class EventSink(Protocol):
    def add(self, payload: dict[str, Any], owner: str) -> str: ...


class BufferSink:
    def add(self, payload: dict[str, Any], owner: str) -> str:
        return buffer.add_event(payload, owner=owner)


@dataclass
class _OpenTab:
    tab: Tab
    owner: str
    start: datetime


class BrowserTracker:
    """Turns tab updates into closed source='browser' events.

    State: the latest tab the browser reported (`tab`), and the event being
    timed (`open`). reconcile() makes `open` match what should be recorded right
    now. Each write happens before the state changes, so a failed write (DB
    locked) is retried on the next reconcile.
    """

    def __init__(
        self,
        sink: EventSink,
        gate: Callable[[], RecordingDecision],
        idle_provider: IdleProvider | None,
        idle_threshold: float,
        min_event_sec: float,
        clock: Clock,
    ) -> None:
        self.sink = sink
        self.gate = gate
        self.idle_provider = idle_provider
        self.idle_threshold = idle_threshold
        self.min_event_sec = min_event_sec
        self.clock = clock
        self.tab: Tab | None = None
        self.open: _OpenTab | None = None
        self._lock = threading.Lock()

    def on_message(self, tab: Tab | None, at: datetime) -> None:
        with self._lock:
            self.tab = tab
            self._reconcile(at)

    def tick(self) -> None:
        """Periodic check for logout and idle, which send no message."""
        with self._lock:
            self._reconcile(self.clock())

    def flush(self) -> None:
        """Close the open event (the browser disconnected)."""
        with self._lock:
            self.tab = None
            self._close(self.clock())

    def _reconcile(self, at: datetime) -> None:
        decision = self.gate()
        if not decision.record or decision.owner is None:
            self._close(at)  # logged out: record nothing (--force never applies here)
            return
        idle = self.idle_provider.idle_seconds() if self.idle_provider else 0.0
        if idle >= self.idle_threshold:
            if self.open is not None:
                went_idle = self.clock() - timedelta(seconds=idle)
                self._close(max(self.open.start, min(at, went_idle)))
            return
        desired = self.tab
        if self.open is not None and (
            desired != self.open.tab or decision.owner != self.open.owner
        ):
            self._close(at)
        if desired is not None and self.open is None:
            self.open = _OpenTab(desired, decision.owner, at)

    def _close(self, end: datetime) -> None:
        if self.open is None:
            return
        tab, start = self.open.tab, self.open.start
        duration = max(0.0, (end - start).total_seconds())
        log.debug(
            "close after %.1fs (%s)",
            duration,
            "kept" if duration >= self.min_event_sec else "dropped: too short",
        )
        if duration >= self.min_event_sec:  # skip flicks while cycling through tabs
            self.sink.add(
                {
                    "source": "browser",
                    "app_name": tab.browser,
                    "title": tab.title,
                    "extra": {"domain": tab.domain, "url": tab.url},
                    "start_ts": start.isoformat(timespec="seconds"),
                    "end_ts": end.isoformat(timespec="seconds"),
                    "duration_sec": round(duration),
                },
                self.open.owner,
            )
        self.open = None


# ---------- process plumbing ----------


def detect_browser(reported: object) -> str:
    """Which browser started us: walk up the process tree (Chrome may start the
    host through cmd.exe), falling back to what the extension reported."""
    try:
        proc = psutil.Process(os.getppid())
        for _ in range(4):
            name = proc.name().lower()
            if name in _KNOWN_BROWSERS:
                return _KNOWN_BROWSERS[name]
            parent = proc.parent()
            if parent is None:
                break
            proc = parent
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return (
        reported
        if isinstance(reported, str) and reported in _BROWSER_NAMES
        else "chromium"
    )


def caller(args: list[str]) -> str:
    """Who launched us, for the log. Chromium passes the extension origin
    (chrome-extension://<id>/); Firefox passes the host manifest path, then the
    extension's gecko id."""
    if len(args) >= 2 and not args[0].startswith("chrome-extension://"):
        return args[1]
    return args[0] if args else "?"


def serve(stream: BinaryIO, tracker: BrowserTracker, browser: str | None = None) -> int:
    """Read messages until EOF, feeding the tracker. Returns messages handled."""
    handled = 0
    while True:
        message = read_message(stream)
        if message is None:
            break
        name = browser or detect_browser(message.get("browser"))
        now = tracker.clock()
        tab = tab_from_message(message, name)
        # Never log URLs or titles: only what kind of update this was.
        log.debug("message %d: %s", handled + 1, "tab" if tab else "no tab in focus")
        tracker.on_message(tab, message_time(message, now))
        handled += 1
    tracker.flush()
    return handled


class _Watcher(threading.Thread):
    def __init__(self, tracker: BrowserTracker, interval: float) -> None:
        super().__init__(name="native-host-watcher", daemon=True)
        self.tracker = tracker
        self.interval = interval
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            try:
                self.tracker.tick()
            except Exception:
                log.exception("Watcher tick failed")


def _setup_logging() -> None:
    settings.native_host_log.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        settings.native_host_log, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(process)d %(levelname)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]  # never stdout: that's the messaging channel
    root.setLevel(logging.DEBUG if os.getenv("NATIVE_HOST_DEBUG") else logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)


class NoStdinError(RuntimeError):
    pass


def _binary_stdin(stdin: object = None, platform: str | None = None) -> BinaryIO:
    """The browser's pipe, in binary mode.

    A windowless build (monitor-agentw.exe, pythonw) starts with sys.stdin = None
    even when the browser handed it a pipe, so fall back to the OS-level handle.
    The registered launcher uses the console build anyway (runtime.console_executable).
    """
    stdin = sys.stdin if stdin is None else stdin
    platform = platform or sys.platform
    if stdin is not None and getattr(stdin, "buffer", None) is not None:
        if platform == "win32":
            import msvcrt

            msvcrt.setmode(stdin.fileno(), os.O_BINARY)
        return stdin.buffer
    return _stdin_from_os(platform)


def _stdin_from_os(platform: str) -> BinaryIO:
    try:
        if platform == "win32":
            import ctypes
            import msvcrt

            handle = ctypes.windll.kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
            if handle in (0, -1, None):
                raise OSError("no standard input handle")
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        else:
            fd = 0
        return os.fdopen(fd, "rb", buffering=0)
    except OSError as exc:
        raise NoStdinError(
            f"No stdin from the browser ({exc}). Register the host with the console "
            "build: monitor-agent register"
        ) from exc


def build_tracker() -> BrowserTracker:
    # Same idle source as the collector on every OS (none on Wayland).
    from monitor_agent.collector.base import make_providers

    providers = make_providers()
    for notice in providers.notices:
        log.info("%s", notice)
    idle_provider: IdleProvider | None = providers.idle
    return BrowserTracker(
        sink=BufferSink(),
        gate=decide_recording,
        idle_provider=idle_provider,
        idle_threshold=settings.idle_threshold,
        min_event_sec=settings.browser_min_event_sec,
        clock=lambda: datetime.now(UTC),
    )


def main(argv: list[str] | None = None) -> None:
    """Started by the browser. argv = what the browser passed (origin, or the
    manifest path + gecko id for Firefox); used only for the log."""
    _setup_logging()
    log.info(
        "Native host started (caller %s)",
        caller(sys.argv[1:] if argv is None else argv),
    )
    buffer.init_db()
    tracker = build_tracker()
    watcher = _Watcher(tracker, settings.poll_interval)
    watcher.start()
    try:
        handled = serve(_binary_stdin(), tracker)
        log.info("Browser disconnected after %d message(s)", handled)
    except (ProtocolError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        log.error("Bad message from browser, exiting: %s", exc)
        tracker.flush()
    except NoStdinError as exc:
        log.error("%s", exc)
    finally:
        watcher.stop_event.set()


if __name__ == "__main__":
    main()
