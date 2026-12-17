"""Main loop: poll providers -> change-events -> local buffer.

    python -m monitor_agent.collector.loop            # record (only while logged in)
    python -m monitor_agent.collector.loop --force    # TEMPORARY: record without login
    python -m monitor_agent.collector.loop --report   # print recent buffered events

Event model (all writes go to the local buffer; no server calls in Phase 1):
- source='window'  : written once, when focus moves away (start/end/duration).
- source='idle'    : the gap between the last input and input resuming.
- source='process' : written when an app (by image name) first appears, with no
                     end; updated with end_ts/duration when its last instance exits.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import shutil
import sqlite3
import ssl
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from monitor_agent import auth, buffer, consent, net, sync
from monitor_agent.collector.base import (
    ActiveWindowProvider,
    IdleProvider,
    PlatformProviders,
    ProcessProvider,
    WindowInfo,
    agent_instance,
    make_providers,
    request_stop,
)
from monitor_agent.config import settings
from monitor_agent.gate import RecordingDecision, decide_recording
from monitor_agent.ingest import shell_history
from monitor_agent.redact import redact

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(ts: datetime) -> str:
    return ts.isoformat(timespec="seconds")


def _duration(start: datetime, end: datetime) -> int:
    return max(0, round((end - start).total_seconds()))


# ---------- where events go ----------


class StopSignal(Protocol):
    def wait_for_stop(self, seconds: float) -> bool: ...


class EventSink(Protocol):
    def add(self, payload: dict[str, Any]) -> str: ...
    def update(self, client_event_id: str, payload: dict[str, Any]) -> None: ...


class BufferSink:
    """Writes events to the local SQLite buffer, tagged with the user they were
    recorded for (owner). Only the owner's login ever uploads them; owner=None
    (--force test data) is never uploaded."""

    def __init__(self, db_path: Path | None = None, owner: str | None = None) -> None:
        self.db_path = db_path
        self.owner = owner

    def add(self, payload: dict[str, Any]) -> str:
        return buffer.add_event(payload, self.db_path, owner=self.owner)

    def update(self, client_event_id: str, payload: dict[str, Any]) -> None:
        buffer.update_event(client_event_id, payload, self.db_path)


# ---------- collector state machine ----------


@dataclass
class _OpenWindow:
    info: WindowInfo
    start: datetime

    def same_window(self, other: WindowInfo) -> bool:
        return (self.info.pid, self.info.app_name, self.info.title) == (
            other.pid,
            other.app_name,
            other.title,
        )


@dataclass
class _OpenProcess:
    client_event_id: str
    payload: dict[str, Any]
    start: datetime


class Collector:
    """Turns successive polls into change-events.

    Every write happens before the in-memory state changes. If a write fails
    (e.g. the DB is locked), the next poll tries the same transition again.
    """

    def __init__(
        self,
        window_provider: ActiveWindowProvider,
        idle_provider: IdleProvider,
        process_provider: ProcessProvider | None,
        sink: EventSink,
        idle_threshold: float,
        clock: Clock = utcnow,
    ) -> None:
        self.window_provider = window_provider
        self.idle_provider = idle_provider
        self.process_provider = process_provider
        self.sink = sink
        self.idle_threshold = idle_threshold
        self.clock = clock
        self.current: _OpenWindow | None = None
        self.idle_since: datetime | None = None
        self.processes: dict[str, _OpenProcess] = {}  # key: lower-case image name

    # ----- public -----

    def poll(self) -> None:
        now = self.clock()
        self._poll_window(now)
        if self.process_provider is not None:
            self._poll_processes(now)

    def stop(self) -> None:
        """Close everything that is open (logout, shutdown)."""
        now = self.clock()
        if self.idle_since is not None:
            self._emit_idle(self.idle_since, now)
            self.idle_since = None
        self._close_window(now)
        for key in list(self.processes):
            self._close_process(key, now)

    # ----- windows + idle -----

    def _poll_window(self, now: datetime) -> None:
        idle = self.idle_provider.idle_seconds()
        if idle >= self.idle_threshold:
            if self.idle_since is None:
                went_idle_at = datetime.fromtimestamp(
                    now.timestamp() - idle, tz=now.tzinfo
                )
                if self.current is not None:
                    # Focus time ends when input stopped, not when we noticed.
                    self._close_window(max(self.current.start, went_idle_at))
                self.idle_since = went_idle_at
                log.debug("Idle since %s", _iso(went_idle_at))
            return

        if self.idle_since is not None:
            self._emit_idle(self.idle_since, now)
            self.idle_since = None

        info = self.window_provider.get_active_window()
        if info is None:
            self._close_window(now)
            return
        if self.current is None:
            self.current = _OpenWindow(info, now)
        elif not self.current.same_window(info):
            self._close_window(now)
            self.current = _OpenWindow(info, now)

    def _close_window(self, end: datetime) -> None:
        if self.current is None:
            return
        info, start = self.current.info, self.current.start
        self.sink.add(
            {
                "source": "window",
                "app_name": info.app_name,
                "title": redact(info.title),
                "extra": {"pid": info.pid},
                "start_ts": _iso(start),
                "end_ts": _iso(end),
                "duration_sec": _duration(start, end),
            }
        )
        self.current = None

    def _emit_idle(self, start: datetime, end: datetime) -> None:
        self.sink.add(
            {
                "source": "idle",
                "app_name": None,
                "title": None,
                "extra": {},
                "start_ts": _iso(start),
                "end_ts": _iso(end),
                "duration_sec": _duration(start, end),
            }
        )

    # ----- processes -----

    def _poll_processes(self, now: datetime) -> None:
        assert self.process_provider is not None
        running: dict[str, str] = {}  # lower name -> display name
        visible: set[str] = set()  # lower names with any instance showing a window
        for proc in self.process_provider.running_processes():
            key = proc.name.lower()
            running.setdefault(key, proc.name)
            if proc.has_visible_window:
                visible.add(key)

        for key, name in running.items():
            if key not in self.processes:
                payload = {
                    "source": "process",
                    "app_name": name,
                    "title": None,
                    "extra": {"has_visible_window": key in visible},
                    "start_ts": _iso(now),
                    "end_ts": None,
                    "duration_sec": None,
                }
                client_event_id = self.sink.add(payload)
                self.processes[key] = _OpenProcess(client_event_id, payload, now)
            elif key in visible and not self.processes[key].payload["extra"].get(
                "has_visible_window"
            ):
                # Sticky: an app that ever showed a window stays flagged.
                self._mark_visible(key)

        for key in [k for k in self.processes if k not in running]:
            self._close_process(key, now)

    def _mark_visible(self, key: str) -> None:
        proc = self.processes[key]
        payload = {
            **proc.payload,
            "extra": {**proc.payload["extra"], "has_visible_window": True},
        }
        self.sink.update(proc.client_event_id, payload)
        proc.payload = payload

    def _close_process(self, key: str, end: datetime) -> None:
        proc = self.processes[key]
        closed = {
            **proc.payload,
            "end_ts": _iso(end),
            "duration_sec": _duration(proc.start, end),
        }
        self.sink.update(proc.client_event_id, closed)
        del self.processes[key]


# ---------- recording loop ----------


def build_collector(
    sink: EventSink, providers: PlatformProviders | None = None
) -> Collector:
    """The collector for this OS (collector/base.make_providers picks the
    adapter). Processes are logged on every platform; the focused window and
    idle only where the OS lets the agent read them."""
    from monitor_agent.collector.processes import PsutilProcessProvider

    providers = providers or make_providers()
    return Collector(
        window_provider=providers.window,
        idle_provider=providers.idle,
        process_provider=PsutilProcessProvider(providers.visible_window_pids),
        sink=sink,
        idle_threshold=settings.idle_threshold,
    )


def _try_login(username: str, password: str) -> str | None:
    """For the login dialog: None on success, else the message to show."""
    if not username or not password:
        return "Enter your username and password."
    try:
        auth.login(username, password)
    except auth.AuthError as exc:
        return str(exc)
    log.info("Logged in as %s.", username.lower())
    return None


def _background_gate() -> None:
    """No console (Task Scheduler / pythonw): consent and login through dialogs.

    Declining or closing a dialog leaves the agent unconsented or logged out,
    and the normal gate below then records nothing.
    """
    from monitor_agent import gui  # tkinter only when actually needed

    try:
        if not consent.has_consented():
            if not gui.ask_consent(consent.NOTICE):
                log.info("Consent declined in the dialog: nothing will be recorded.")
                raise SystemExit(0)  # exit 0: Task Scheduler won't restart and re-ask
            buffer.set_consent(True)
            log.info("Consent recorded.")
        if auth.current_session() is None:
            gui.ask_login(buffer.get_state()["username"], _try_login)
    except gui.GuiUnavailable as exc:
        log.error("Can't open the consent/login window (%s).", exc)


def _startup_gate(force: bool, background: bool = False) -> None:
    """Consent (and, interactively, login) before the loop starts."""
    if background:
        _background_gate()
    interactive = not background and sys.stdin is not None and sys.stdin.isatty()
    if not consent.ensure_consent(interactive):
        raise SystemExit(
            "No consent on file, so nothing will be recorded. "
            "Run: python -m monitor_agent.consent"
        )
    if force or auth.current_session() is not None:
        return
    if interactive:
        answer = input("You are logged out. Log in now? [Y/n] ").strip().lower()
        if answer in ("", "y", "yes"):
            auth.prompt_login()
    if auth.current_session() is None:
        log.info(
            "Logged out: recording nothing. Log in from a terminal "
            "(python -m monitor_agent.auth login) and recording starts within %ss.",
            settings.poll_interval,
        )


def _final_sync() -> None:
    try:
        with net.make_client() as client:
            sent = sync.sync_once(client)
        if sent:
            log.info("Synced %d event(s) on shutdown.", sent)
    except (httpx.HTTPError, sync.SyncStopped) as exc:
        log.warning(
            "Shutdown sync skipped (%s); events stay queued for next time.", exc
        )


_NOT_RECORDING = RecordingDecision(False, None)


def _ingest_terminal(
    sources: list[shell_history.HistorySource], decision: RecordingDecision
) -> None:
    """Read new shell-history commands; problems are logged, never fatal."""
    for source in sources:
        try:
            shell_history.ingest(source, decision)
        except (OSError, sqlite3.OperationalError) as exc:
            log.warning("Terminal history read failed, will retry: %s", exc)


def run(force: bool, background: bool = False) -> None:
    instance = agent_instance(str(settings.token_store))
    if instance.already_running:
        instance.close()
        log.info("Another Monitor agent is already running for this buffer; exiting.")
        raise SystemExit(0)
    try:
        _run(force, background, instance)
    finally:
        instance.close()


def _run(force: bool, background: bool, instance: StopSignal) -> None:
    try:
        net.ssl_context()  # a bad MONITOR_CA_FILE fails now, not silently in sync
    except (OSError, ssl.SSLError) as exc:
        raise SystemExit(f"TLS setup failed: {exc}") from None
    buffer.init_db()
    buffer.backup_on_startup()
    _startup_gate(force, background)

    sink = BufferSink()
    providers = make_providers()
    for notice in providers.notices:
        log.warning("%s", notice)
    log.info(
        "Collector: %s (focused window %s).",
        providers.name,
        "off; processes and shell history only" if providers.degraded else "on",
    )
    collector = build_collector(sink, providers)
    syncer = sync.SyncThread()
    syncer.start()
    terminal = shell_history.default_sources()
    log.info(
        "Terminal history: %s",
        (
            ", ".join(s.name for s in terminal)
            if terminal and settings.terminal_logging
            else "off"
        ),
    )

    if force:
        log.warning(
            "--force: records even when logged out. Those events stay local (never synced)."
        )
    log.info(
        "Polling every %ss (idle after %ss), syncing every %ss to %s. %s",
        settings.poll_interval,
        settings.idle_threshold,
        settings.sync_interval,
        settings.server_url,
        (
            "Stop: python -m monitor_agent.collector.loop --stop"
            if background
            else "Ctrl+C to stop."
        ),
    )

    recording: RecordingDecision | None = None
    next_terminal = 0.0  # monotonic time of the next history read
    try:
        while True:
            started = time.monotonic()
            try:
                decision = decide_recording(force)
                if recording is not None and recording != decision:
                    # Logged out, or a different user: close everything under the old owner.
                    _ingest_terminal(terminal, recording)  # commands typed until now
                    collector.stop()
                    log.info(
                        "Recording stopped (%s).", recording.owner or "local test data"
                    )
                    recording = None
                if decision.record:
                    if recording is None:
                        sink.owner = decision.owner
                        recording = decision
                        # Start counting commands from now (nothing from before).
                        _ingest_terminal(terminal, decision)
                        next_terminal = time.monotonic() + settings.sync_interval
                        log.info(
                            "Recording as %s.",
                            decision.owner or "local test data (--force)",
                        )
                    collector.poll()
                if time.monotonic() >= next_terminal:
                    # Every SYNC_INTERVAL, not every poll. Logged out = file not read.
                    _ingest_terminal(terminal, decision)
                    next_terminal = time.monotonic() + settings.sync_interval
            except sqlite3.OperationalError as exc:
                # e.g. the sync client briefly locks the file; retry next poll.
                log.warning("Buffer write failed, will retry: %s", exc)
            elapsed = time.monotonic() - started
            if instance.wait_for_stop(max(0.0, settings.poll_interval - elapsed)):
                log.info("Stop requested; stopping...")
                break
    except KeyboardInterrupt:
        log.info("Stopping...")
    finally:
        syncer.stop()
        if recording is not None:
            _ingest_terminal(terminal, recording)  # last commands before stopping
        # Commands typed while the agent isn't running are never recorded.
        _ingest_terminal(terminal, _NOT_RECORDING)
        try:
            collector.stop()
        except sqlite3.OperationalError as exc:
            log.error("Could not flush open events on shutdown: %s", exc)
        _final_sync()
        buffer.checkpoint()
        total, unsynced = buffer.counts()
        log.info(
            "Stopped. Buffer holds %d events (%d waiting to sync).", total, unsynced
        )


# ---------- report ----------


def _fmt_duration(seconds: int | None, source: str | None = None) -> str:
    if source == "terminal":
        return "-"  # point events: history files have no durations
    if seconds is None:
        return "open"
    hours, rem = divmod(int(seconds), 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _fmt_time(iso_ts: str | None) -> str:
    if not iso_ts:
        return ""
    return datetime.fromisoformat(iso_ts).astimezone().strftime("%m-%d %H:%M:%S")


def _clip(text: str, width: int) -> str:
    text = " ".join(text.split())  # flatten newlines/tabs
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def format_report(events: list[dict[str, Any]], width: int = 120) -> str:
    """Text table, oldest first: time, source, app, title, duration."""
    if not events:
        return "No buffered events yet."
    cols = {"time": 14, "source": 8, "app": 24, "duration": 8}
    title_w = max(20, width - sum(cols.values()) - 2 * len(cols))
    header = (
        f"{'TIME':<{cols['time']}}  {'SOURCE':<{cols['source']}}  {'APP':<{cols['app']}}  "
        f"{'TITLE':<{title_w}}  {'DURATION':>{cols['duration']}}"
    )
    lines = [header, "-" * len(header)]
    for ev in reversed(events):
        lines.append(
            f"{_fmt_time(ev.get('start_ts')):<{cols['time']}}  "
            f"{ev.get('source', ''):<{cols['source']}}  "
            f"{_clip(ev.get('app_name') or '-', cols['app']):<{cols['app']}}  "
            f"{_clip(ev.get('title') or '', title_w):<{title_w}}  "
            f"{_fmt_duration(ev.get('duration_sec'), ev.get('source')):>{cols['duration']}}"
        )
    return "\n".join(lines)


def report(limit: int, source: str | None) -> None:
    buffer.init_db()
    # Fetch extra rows when filtering so the filtered list still has `limit` rows.
    events = buffer.recent_events(limit if source is None else limit * 20)
    if source:
        events = [e for e in events if e.get("source") == source][:limit]
    # Rows are queued when an event closes; show them in the order they happened.
    events.sort(key=lambda e: e.get("start_ts") or "", reverse=True)
    width = shutil.get_terminal_size((120, 20)).columns
    print(format_report(events, width))
    total, unsynced = buffer.counts()
    print(f"\n{len(events)} shown | {total} buffered | {unsynced} unsynced")


# ---------- CLI ----------


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=prog or "python -m monitor_agent.collector.loop"
    )
    parser.add_argument(
        "--report", action="store_true", help="print recent buffered events"
    )
    parser.add_argument(
        "--limit", type=int, default=settings.report_limit, help="rows for --report"
    )
    parser.add_argument(
        "--source",
        choices=["window", "idle", "process", "browser", "terminal"],
        help="only show this source in --report",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="testing: also record while logged out (those events are never synced)",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="no console (Task Scheduler/pythonw): dialogs for consent+login, log to AGENT_LOG",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="ask the running agent to flush its events and exit",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)
    # pythonw gives no stdin/stderr at all: run as background even without the flag.
    background = args.background or sys.stderr is None or sys.stdin is None

    _setup_logging(args.verbose, background)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no per-request INFO lines
    # Window titles can hold any Unicode; never crash on a legacy console encoding.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    if args.stop:
        stop_agent()
    elif args.report:
        report(args.limit, args.source)
    elif background:
        try:
            run(args.force, background=True)
        except Exception:
            log.exception("Agent crashed")
            raise
    else:
        run(args.force)


def stop_agent() -> None:
    if request_stop(str(settings.token_store)):
        print("Stop requested. The agent flushes open events and exits within seconds.")
    else:
        raise SystemExit("No running Monitor agent found for this buffer.")


def _setup_logging(verbose: bool, background: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)s %(message)s"
    if not background:
        logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")
        return
    settings.agent_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        settings.agent_log, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    logging.basicConfig(level=level, format=fmt, handlers=[handler])


if __name__ == "__main__":
    main()
