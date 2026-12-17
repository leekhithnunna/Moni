"""Final phase, agent side: native notifications (one notify(), per-OS
backends, silent degradation), tray state + transitions, the collector
supervisor, and the Pause gate. No real tray, dialog or process is ever opened
(conftest guards that). Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest
from test_agent_sync import FakeServer, logged_in

from monitor_agent import buffer, gate, notify, tray
from monitor_agent.tray import Snapshot, TrayState


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


class Spawn:
    """Stands in for subprocess.Popen: records commands, starts nothing."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):
        self.calls.append(list(cmd))


def which_only(*present: str):
    return lambda name: f"/usr/bin/{name}" if name in present else None


# ---------- notify(): dispatch per OS ----------


@pytest.fixture(autouse=True)
def _no_tray_icon():
    notify.register_tray_icon(None)
    yield
    notify.register_tray_icon(None)


def test_windows_uses_the_tray_icon_when_it_runs():
    class Icon:
        HAS_NOTIFICATION = True

        def __init__(self):
            self.shown = []

        def notify(self, message, title):
            self.shown.append((title, message))

    icon, spawn = Icon(), Spawn()
    notify.register_tray_icon(icon)
    assert notify.notify("Monitoring started", "hi", platform="win32", popen=spawn)
    assert icon.shown == [("Monitoring started", "hi")] and spawn.calls == []


def test_windows_without_tray_sends_a_hidden_powershell_toast():
    spawn = Spawn()
    ok = notify.notify(
        "Monitoring <paused>",
        "it's off",
        platform="win32",
        which=which_only("powershell"),
        popen=spawn,
    )
    assert ok
    cmd = spawn.calls[0]
    assert cmd[0].endswith("powershell") and "-EncodedCommand" in cmd
    script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
    assert "ToastNotificationManager" in script
    assert "Monitoring &lt;paused&gt;" in script  # XML-escaped
    assert "it''s off" in script  # PowerShell single-quote escaped


def test_macos_outside_a_bundle_uses_osascript(monkeypatch):
    monkeypatch.setattr(notify, "_in_app_bundle", lambda: False)
    spawn = Spawn()
    assert notify.notify(
        'Say "hi"', "msg", platform="darwin", which=which_only("osascript"), popen=spawn
    )
    assert spawn.calls == [
        [
            "/usr/bin/osascript",
            "-e",
            'display notification "msg" with title "Say \\"hi\\""',
        ],
    ]


def test_macos_app_bundle_uses_user_notifications(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "_in_app_bundle", lambda: True)
    monkeypatch.setattr(
        notify, "_macos_user_notification", lambda t, m: sent.append((t, m))
    )
    spawn = Spawn()
    assert notify.notify(
        "T", "M", platform="darwin", which=which_only("osascript"), popen=spawn
    )
    assert sent == [("T", "M")] and spawn.calls == []


def test_macos_without_pyobjc_falls_back(monkeypatch):
    def no_pyobjc():
        raise ImportError("Foundation")

    monkeypatch.setattr(notify, "_in_app_bundle", no_pyobjc)
    spawn = Spawn()
    assert notify.notify(
        "T", "M", platform="darwin", which=which_only("osascript"), popen=spawn
    )
    assert spawn.calls[0][0] == "/usr/bin/osascript"


def test_linux_uses_notify_send():
    spawn = Spawn()
    assert notify.notify(
        "T", "M", platform="linux", which=which_only("notify-send"), popen=spawn
    )
    assert spawn.calls[0][0] == "/usr/bin/notify-send"
    assert spawn.calls[0][-2:] == ["T", "M"]


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux", "freebsd"])
def test_no_backend_degrades_silently(platform, monkeypatch):
    monkeypatch.setattr(notify, "_in_app_bundle", lambda: False)
    assert (
        notify.notify("T", "M", platform=platform, which=which_only(), popen=Spawn())
        is False
    )


def test_a_failing_backend_never_raises():
    def broken(*_a, **_k):
        raise OSError("boom")

    assert (
        notify.notify(
            "T", "M", platform="linux", which=which_only("notify-send"), popen=broken
        )
        is False
    )


# ---------- tray state + transitions ----------

OUT = Snapshot(TrayState.LOGGED_OUT, True, None)
NO_CONSENT = Snapshot(TrayState.LOGGED_OUT, False, None)
REC = Snapshot(TrayState.RECORDING, True, "alice")
PAUSE = Snapshot(TrayState.PAUSED, True, "alice")


def test_snapshot_reads_the_shared_state(db):
    assert tray.read_snapshot(db).state is TrayState.LOGGED_OUT
    assert tray.read_snapshot(db).label == "Consent needed"
    logged_in(db, FakeServer())
    snap = tray.read_snapshot(db)
    assert snap == REC and snap.label == "Recording as alice"
    buffer.set_paused(True, db)
    assert tray.read_snapshot(db) == PAUSE
    buffer.set_logged_out(db)
    snap = tray.read_snapshot(db)  # the username stays only to prefill the login form
    assert snap.state is TrayState.LOGGED_OUT and snap.consented


@pytest.mark.parametrize(
    ("prev", "new", "expected", "title"),
    [
        (None, REC, None, tray.STARTED),  # auto-start on tray launch
        (OUT, REC, "login", tray.STARTED),
        (REC, PAUSE, "pause", tray.PAUSED),
        (PAUSE, REC, "resume", tray.STARTED),
        (REC, OUT, "logout", tray.PAUSED),  # logout = paused
        (REC, OUT, None, tray.LOG_IN_AGAIN),  # expired / revoked
        (PAUSE, OUT, None, tray.LOG_IN_AGAIN),
        (None, OUT, None, tray.LOG_IN_AGAIN),
        (None, NO_CONSENT, None, tray.CONSENT_NEEDED),
        (REC, REC, None, None),  # nothing changed: no notification
        (OUT, OUT, "login", None),  # closed the login window
    ],
)
def test_transition_messages(prev, new, expected, title):
    message = tray.transition_message(prev, new, expected)
    assert (message[0] if message else None) == title


def make_controller(states: list[Snapshot], **actions):
    shown: list[tuple[str, str]] = []
    changes: list[Snapshot] = []
    calls: list[str] = []
    it = iter(states)
    current = {"snap": states[0]}

    def read():
        current["snap"] = next(it, current["snap"])
        return current["snap"]

    acts = tray.Actions(
        login_dialog=actions.get("login_dialog", lambda: calls.append("login") or 0),
        logout=lambda: calls.append("logout"),
        set_paused=lambda p: calls.append(f"paused={p}"),
        open_url=lambda url: calls.append(url),
    )
    ctl = tray.TrayController(
        acts,
        read=read,
        show=lambda t, m: shown.append((t, m)),
        on_change=changes.append,
        dashboard_url="https://m.example/dashboard",
    )
    return ctl, shown, changes, calls


def test_login_from_the_tray_starts_monitoring_with_a_notification():
    ctl, shown, changes, calls = make_controller([OUT, REC])
    ctl.refresh()
    shown.clear()
    ctl.log_in()
    assert calls == ["login"]
    assert [t for t, _ in shown] == [tray.STARTED]
    assert changes[-1] == REC


def test_pause_resume_and_logout_notify():
    ctl, shown, _, calls = make_controller([REC, PAUSE, REC, OUT])
    ctl.refresh()
    ctl.toggle_pause()
    ctl.toggle_pause()
    ctl.log_out()
    assert calls == ["paused=True", "paused=False", "logout"]
    assert [t for t, _ in shown] == [
        tray.STARTED,
        tray.PAUSED,
        tray.STARTED,
        tray.PAUSED,
    ]
    assert "Logged out" in shown[-1][1]


def test_pause_does_nothing_while_logged_out():
    ctl, _, _, calls = make_controller([OUT])
    ctl.refresh()
    ctl.toggle_pause()
    assert calls == []


def test_declined_consent_in_the_login_window_notifies():
    ctl, shown, _, _ = make_controller([NO_CONSENT], login_dialog=lambda: 2)
    ctl.refresh()
    shown.clear()
    ctl.log_in()
    assert [t for t, _ in shown] == [tray.CONSENT_NEEDED]


def test_session_ending_elsewhere_asks_to_log_in_again():
    ctl, shown, _, _ = make_controller([REC, OUT])
    ctl.refresh()
    ctl.refresh()  # the token expired / an admin forced a logout
    assert shown[-1][0] == tray.LOG_IN_AGAIN


def test_open_dashboard():
    ctl, _, _, calls = make_controller([OUT])
    ctl.open_dashboard()
    assert calls == ["https://m.example/dashboard"]


# ---------- the collector child ----------


class FakeProc:
    def __init__(self):
        self.code = None
        self.waited = False

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.waited = True

    def terminate(self):
        self.code = -1


def supervisor(elsewhere: bool = False):
    procs: list[FakeProc] = []
    stops: list[str] = []
    now = {"t": 0.0}

    def popen(cmd, **kwargs):
        assert kwargs["env"][tray.runtime.TRAY_CHILD_ENV] == "1"  # child skips dialogs
        assert kwargs["stdin"] is subprocess.DEVNULL
        procs.append(FakeProc())
        return procs[-1]

    sup = tray.CollectorSupervisor(
        ["agent", "run", "--headless", "--background"],
        "key",
        popen=popen,
        running_elsewhere=lambda k: elsewhere,
        request_stop=lambda k: stops.append(k) or True,
        clock=lambda: now["t"],
    )
    return sup, procs, stops, now


def test_collector_command_is_the_headless_agent():
    cmd = tray.collector_command()
    assert "--headless" in cmd and "--background" in cmd


def test_supervisor_restarts_a_crashed_collector_after_a_delay():
    sup, procs, _, now = supervisor()
    sup.start()
    sup.start()  # already running: no second copy
    assert len(procs) == 1
    procs[0].code = 1
    sup.check()
    sup.maybe_restart()
    assert len(procs) == 1  # not yet
    now["t"] = tray.RESTART_AFTER_SECONDS + 1
    sup.maybe_restart()
    assert len(procs) == 2 and not sup.stopped


def test_clean_collector_exit_means_the_tray_quits_too():
    sup, procs, _, now = supervisor()
    sup.start()
    procs[0].code = 0  # `run --stop` / `service stop`
    sup.check()
    now["t"] = 999
    sup.maybe_restart()
    assert sup.stopped and len(procs) == 1


def test_supervisor_does_not_start_a_second_agent():
    sup, procs, _, _ = supervisor(elsewhere=True)
    sup.start()
    assert procs == []


def test_quit_stops_the_collector_gracefully():
    sup, procs, stops, _ = supervisor()
    sup.start()
    sup.stop()
    assert stops == ["key"] and procs[0].waited and sup.stopped


def test_tray_icon_images_exist_for_every_state():
    for state in TrayState:
        image = tray.icon_image(state)
        assert image.size == (64, 64)


# ---------- Pause gate (shared by the collector and the browser host) ----------


def test_pause_stops_recording_and_a_new_login_unpauses(db):
    server = FakeServer()
    logged_in(db, server)
    assert gate.decide_recording(db_path=db).record
    buffer.set_paused(True, db)
    assert not gate.decide_recording(db_path=db).record
    assert not gate.decide_recording(force=True, db_path=db).record  # even --force
    buffer.set_paused(False, db)
    assert gate.decide_recording(db_path=db).record
    buffer.set_paused(True, db)
    logged_in(db, server)  # logging in again starts unpaused
    assert gate.decide_recording(db_path=db).record
