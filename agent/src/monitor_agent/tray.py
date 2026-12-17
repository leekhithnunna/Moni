"""System tray (Windows, Linux) / menu-bar (macOS) app: the normal way to run
the agent. `monitor-agent run` starts it; `run --headless` is the old console
agent without a tray.

The tray records nothing itself. It is a small UI process that
- runs the existing collector as a child (`run --headless --background`), and
  restarts it after a crash;
- reads and writes the same state the collector and the browser host already
  obey (agent_state in the buffer DB: consent, login, paused), so Log out and
  Pause stop recording within one poll through the shared gate (gate.py);
- shows consent + login in a short-lived child (`login --gui`), because macOS
  wants both the tray and tkinter on the main thread;
- notifies on every change: started / paused / please log in again / consent.

States: logged-out (also: no consent yet), recording, paused.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from monitor_agent import auth, buffer, notify, runtime
from monitor_agent.config import settings

log = logging.getLogger(__name__)

POLL_SECONDS = 2.0
RESTART_AFTER_SECONDS = 30.0
TRAY_LOCK_SUFFIX = ".tray"
HEADLESS_MODULE = "monitor_agent.collector.loop"
_CREATE_NO_WINDOW = 0x08000000
ASSETS = Path(__file__).resolve().with_name("assets")


class TrayState(str, Enum):
    LOGGED_OUT = "logged-out"
    RECORDING = "recording"
    PAUSED = "paused"


@dataclass(frozen=True)
class Snapshot:
    state: TrayState
    consented: bool
    username: str | None

    @property
    def label(self) -> str:
        if self.state is TrayState.RECORDING:
            return f"Recording as {self.username}"
        if self.state is TrayState.PAUSED:
            return f"Paused ({self.username})"
        return "Logged out: not recording" if self.consented else "Consent needed"


def read_snapshot(db_path: Path | None = None) -> Snapshot:
    """The same facts the recording gate uses."""
    state = buffer.get_state(db_path)
    consented = bool(state["consented"])
    session = auth.current_session(db_path)
    if not consented or session is None:
        return Snapshot(TrayState.LOGGED_OUT, consented, state.get("username"))
    if state.get("paused"):
        return Snapshot(TrayState.PAUSED, True, session[0])
    return Snapshot(TrayState.RECORDING, True, session[0])


# ---------- notifications for state changes ----------

STARTED = "Monitoring started"
PAUSED = "Monitoring paused"
LOG_IN_AGAIN = "Please log in again"
CONSENT_NEEDED = "Consent needed"


def transition_message(
    prev: Snapshot | None, new: Snapshot, expected: str | None = None
) -> tuple[str, str] | None:
    """(title, text) to show for prev -> new, or None. `expected` is the action
    the user just took from the menu (login, logout, pause, resume)."""
    if prev is not None and prev.state is new.state and prev.consented == new.consented:
        return None
    if new.state is TrayState.RECORDING:
        return (
            STARTED,
            f"Recording as {new.username}. Pause or log out from the Monitor icon.",
        )
    if new.state is TrayState.PAUSED:
        return PAUSED, "Recording is paused. Choose Resume in the Monitor icon's menu."
    if not new.consented:
        return (
            CONSENT_NEEDED,
            "Accept the notice (Monitor icon > Log in) to start monitoring.",
        )
    if expected == "logout":
        return PAUSED, "Logged out: nothing is recorded until you log in again."
    if prev is None or prev.state is not TrayState.LOGGED_OUT:
        # Not the user's doing: token expired, password changed or an admin ended it.
        return LOG_IN_AGAIN, "Your login ended. Nothing is recorded until you log in."
    return None


# ---------- the collector child ----------


def self_command(*args: str, windowless: bool = True) -> list[str]:
    """Run this program again: `<exe> args` frozen, `python -m monitor_agent args`."""
    if runtime.is_frozen():
        exe = runtime.windowless_executable() if windowless else sys.executable
        return [exe, *args]
    return [sys.executable, "-m", "monitor_agent", *args]


def collector_command() -> list[str]:
    return runtime.launch_command(
        "run", ["--headless", "--background"], HEADLESS_MODULE, executable=_child_exe()
    )


def _child_exe() -> str:
    return runtime.windowless_executable() if runtime.is_frozen() else sys.executable


def _spawn_kwargs() -> dict[str, Any]:
    env = {**os.environ, runtime.TRAY_CHILD_ENV: "1"}
    kwargs: dict[str, Any] = {"env": env, "stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    return kwargs


def agent_running_elsewhere(key: str) -> bool:
    from monitor_agent.collector.base import agent_instance

    probe = agent_instance(key)
    try:
        return probe.already_running
    finally:
        probe.close()


class CollectorSupervisor:
    """Keeps one collector running. Exit 0 = it was asked to stop (`run --stop`,
    `service stop`): the tray then quits too. Any other exit = restart later."""

    def __init__(
        self,
        command: list[str],
        key: str,
        *,
        popen: Callable[..., Any] = subprocess.Popen,
        running_elsewhere: Callable[[str], bool] = agent_running_elsewhere,
        request_stop: Callable[[str], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.command = command
        self.key = key
        self._popen = popen
        self._running_elsewhere = running_elsewhere
        self._request_stop = request_stop
        self._clock = clock
        self.proc: Any = None
        self.restart_at = 0.0
        self.stopped = False  # the collector exited cleanly: time for the tray to go

    def start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        if self._running_elsewhere(self.key):
            log.info(
                "A collector is already running (started elsewhere); not starting another."
            )
            return
        log.info("Starting the collector: %s", " ".join(self.command))
        self.proc = self._popen(self.command, **_spawn_kwargs())

    def check(self) -> None:
        """Call every poll."""
        if self.proc is None:
            return
        code = self.proc.poll()
        if code is None:
            return
        self.proc = None
        if code == 0:
            log.info("The collector stopped (stop requested).")
            self.stopped = True
            return
        log.warning(
            "The collector exited with %s; restarting in %ss.",
            code,
            RESTART_AFTER_SECONDS,
        )
        self.restart_at = self._clock() + RESTART_AFTER_SECONDS

    def maybe_restart(self) -> None:
        due = self.restart_at and self._clock() >= self.restart_at
        if self.proc is None and not self.stopped and due:
            self.restart_at = 0.0
            self.start()

    def stop(self, timeout: float = 25.0) -> None:
        """Graceful: the collector closes open events and does a final sync."""
        stopper = self._request_stop
        if stopper is None:
            from monitor_agent.collector.base import request_stop as stopper
        stopper(self.key)
        if self.proc is not None:
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                log.warning("Collector didn't stop in %ss; terminating it.", timeout)
                self.proc.terminate()
        self.stopped = True


# ---------- the controller: state + menu actions (no GUI toolkit here) ----------


@dataclass
class Actions:
    """Side effects, injectable for tests."""

    login_dialog: Callable[[], int]  # exit code of `login --gui`
    logout: Callable[[], None]
    set_paused: Callable[[bool], None]
    open_url: Callable[[str], Any]


def default_actions() -> Actions:
    def login_dialog() -> int:
        return subprocess.run(
            self_command("login", "--gui"), check=False, **_spawn_kwargs()
        ).returncode

    return Actions(
        login_dialog=login_dialog,
        logout=auth.logout,
        set_paused=buffer.set_paused,
        open_url=webbrowser.open,
    )


class TrayController:
    def __init__(
        self,
        actions: Actions,
        *,
        read: Callable[[], Snapshot] = read_snapshot,
        show: Callable[[str, str], Any] = notify.notify,
        on_change: Callable[[Snapshot], None] | None = None,
        dashboard_url: str | None = None,
    ) -> None:
        self.actions = actions
        self._read = read
        self._show = show
        self.on_change = on_change
        self.dashboard_url = dashboard_url or settings.server_url + "/dashboard"
        self.snapshot: Snapshot | None = None
        self._expected: str | None = None
        self._lock = threading.RLock()
        self._dialog_open = False

    def refresh(self) -> Snapshot:
        with self._lock:
            new = self._read()
            message = transition_message(self.snapshot, new, self._expected)
            changed = new != self.snapshot
            self.snapshot, self._expected = new, None
        if message:
            self._show(*message)
        if changed and self.on_change:
            self.on_change(new)
        return new

    # menu actions

    def log_in(self) -> None:
        """Consent (if needed) then login, in a child process. Returns at once if
        a dialog is already open."""
        with self._lock:
            if self._dialog_open:
                return
            self._dialog_open = True
            self._expected = "login"
        try:
            code = self.actions.login_dialog()
        finally:
            self._dialog_open = False
        if code == 2:
            self._show(
                CONSENT_NEEDED, "You declined the notice, so nothing is recorded."
            )
        self.refresh()

    def log_out(self) -> None:
        with self._lock:
            self._expected = "logout"
        self.actions.logout()
        self.refresh()

    def toggle_pause(self) -> None:
        current = self.snapshot or self._read()
        if current.state is TrayState.LOGGED_OUT:
            return
        pausing = current.state is TrayState.RECORDING
        with self._lock:
            self._expected = "pause" if pausing else "resume"
        self.actions.set_paused(pausing)
        self.refresh()

    def open_dashboard(self) -> None:
        self.actions.open_url(self.dashboard_url)


# ---------- the tray icon (pystray) ----------

_DOT = {
    TrayState.RECORDING: (26, 127, 55),  # green
    TrayState.PAUSED: (191, 135, 0),  # amber
    TrayState.LOGGED_OUT: (110, 110, 110),  # gray
}


def icon_image(state: TrayState) -> Any:
    """The bundled icon with a status dot; logged out = also dimmed."""
    from PIL import Image, ImageDraw, ImageEnhance

    base = Image.open(ASSETS / "icon.png").convert("RGBA").resize((64, 64))
    if state is TrayState.LOGGED_OUT:
        alpha = base.getchannel("A")
        base = ImageEnhance.Color(base).enhance(0.0)
        base.putalpha(alpha.point(lambda a: int(a * 0.75)))
    draw = ImageDraw.Draw(base)
    draw.ellipse((38, 38, 63, 63), fill=(255, 255, 255, 255))
    draw.ellipse((42, 42, 59, 59), fill=(*_DOT[state], 255))
    return base


def _build_menu(
    pystray: Any, controller: TrayController, quit_app: Callable[[], None]
) -> Any:
    item, menu = pystray.MenuItem, pystray.Menu

    def state() -> TrayState:
        return (
            controller.snapshot.state if controller.snapshot else TrayState.LOGGED_OUT
        )

    def in_background(fn: Callable[[], None]) -> Callable[..., None]:
        return lambda *_: threading.Thread(target=fn, daemon=True).start()

    return menu(
        item(
            lambda _: controller.snapshot.label if controller.snapshot else "Starting…",
            None,
            enabled=False,
        ),
        menu.SEPARATOR,
        item(
            "Log in…",
            in_background(controller.log_in),
            visible=lambda _: state() is TrayState.LOGGED_OUT,
            default=True,
        ),
        item(
            lambda _: (
                "Resume recording" if state() is TrayState.PAUSED else "Pause recording"
            ),
            in_background(controller.toggle_pause),
            visible=lambda _: state() is not TrayState.LOGGED_OUT,
        ),
        item(
            "Log out",
            in_background(controller.log_out),
            visible=lambda _: state() is not TrayState.LOGGED_OUT,
        ),
        item("Open dashboard", lambda *_: controller.open_dashboard()),
        menu.SEPARATOR,
        item("Quit Monitor", lambda *_: quit_app()),
    )


def run(verbose: bool = False) -> int:
    """Start the tray. Returns an exit code; raises TrayUnavailable when no tray
    can be shown (the caller then runs the headless agent instead)."""
    _setup_logging(verbose)
    buffer.init_db()
    key = str(settings.token_store)

    from monitor_agent.collector.base import agent_instance

    me = agent_instance(key + TRAY_LOCK_SUFFIX)
    if me.already_running:
        me.close()
        log.info("The Monitor tray is already running.")
        return 0
    try:
        return _run_tray(key, me)
    finally:
        me.close()


class TrayUnavailable(RuntimeError):
    pass


def _run_tray(key: str, me: Any) -> int:
    try:
        import pystray
    except Exception as exc:
        raise TrayUnavailable(f"pystray unavailable: {exc}") from exc

    supervisor = CollectorSupervisor(collector_command(), key)
    icon: Any = None
    quitting = threading.Event()

    def on_change(snap: Snapshot) -> None:
        if icon is not None:
            icon.icon = icon_image(snap.state)
            icon.title = f"Monitor: {snap.label}"
            icon.update_menu()

    controller = TrayController(default_actions(), on_change=on_change)

    def quit_app() -> None:
        if quitting.is_set():
            return
        quitting.set()
        log.info("Quit from the tray: stopping the collector.")
        supervisor.stop()
        icon.stop()

    try:
        icon = pystray.Icon(
            "monitor-agent",
            icon_image(TrayState.LOGGED_OUT),
            "Monitor",
            menu=_build_menu(pystray, controller, quit_app),
        )
    except Exception as exc:
        raise TrayUnavailable(f"cannot create the tray icon: {exc}") from exc
    notify.register_tray_icon(icon)

    def background(ic: Any) -> None:
        ic.visible = True
        supervisor.start()
        first = controller.refresh()
        if first.state is TrayState.LOGGED_OUT:
            controller.log_in()  # first run / signed out: consent + login right away
        while not quitting.is_set():
            time.sleep(POLL_SECONDS)
            supervisor.check()
            if supervisor.stopped:  # `service stop` / `run --stop`: everything goes
                quitting.set()
                ic.stop()
                break
            supervisor.maybe_restart()
            controller.refresh()

    try:
        icon.run(setup=background)
    except Exception as exc:
        if not quitting.is_set():
            raise TrayUnavailable(f"tray failed: {exc}") from exc
    finally:
        notify.register_tray_icon(None)
        if not supervisor.stopped:
            supervisor.stop()
    return 0


def _setup_logging(verbose: bool) -> None:
    settings.agent_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        settings.agent_log.with_name("tray.log"),
        maxBytes=1_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    handlers: list[logging.Handler] = [handler]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s [tray] %(message)s",
        handlers=handlers,
        force=True,
    )
