"""Cross-platform collector (macOS/Linux) and zsh/bash history.

The macOS and X11 libraries are faked, so these run on any OS.
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from monitor_agent import buffer
from monitor_agent.collector import base, linux, loop, macos
from monitor_agent.collector.base import NoActiveWindow, NoIdle, ProcessInfo
from monitor_agent.gate import RecordingDecision
from monitor_agent.ingest import shell_history as sh

LOGGED_IN = RecordingDecision(True, "alice")
T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)


# ---------- fakes ----------


def fake_quartz(windows: list[dict], screen_recording: bool = True, idle: float = 3.0):
    q = types.ModuleType("Quartz")
    q.kCGWindowListOptionOnScreenOnly = 1
    q.kCGWindowListExcludeDesktopElements = 16
    q.kCGNullWindowID = 0
    q.kCGWindowOwnerPID = "kCGWindowOwnerPID"
    q.kCGWindowLayer = "kCGWindowLayer"
    q.kCGWindowName = "kCGWindowName"
    q.kCGEventSourceStateCombinedSessionState = 0
    q.kCGAnyInputEventType = 0xFFFFFFFF
    q.CGWindowListCopyWindowInfo = lambda _opts, _rel: windows
    q.CGPreflightScreenCaptureAccess = lambda: screen_recording
    q.CGEventSourceSecondsSinceLastEventType = lambda _state, _kind: idle
    return q


def fake_appkit(pid: int, name: str):
    class App:
        def processIdentifier(self):
            return pid

        def localizedName(self):
            return name

    class Workspace:
        def frontmostApplication(self):
            return App()

    a = types.ModuleType("AppKit")
    a.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: Workspace())
    return a


class FakeXWindow:
    def __init__(self, props: dict, wm_name: str = "", wm_class=("code", "Code")):
        self.props, self.wm_name, self.wm_class = props, wm_name, wm_class

    def get_full_property(self, atom, _kind):
        value = self.props.get(atom)
        return None if value is None else types.SimpleNamespace(value=value)

    def get_wm_name(self):
        return self.wm_name

    def get_wm_class(self):
        return self.wm_class

    def screensaver_query_info(self):
        return types.SimpleNamespace(idle=4500)


class FakeDisplay:
    def __init__(self, windows: dict[int, FakeXWindow], active: int, screensaver=True):
        self.windows = windows
        self.root = FakeXWindow(
            {"_NET_ACTIVE_WINDOW": [active], "_NET_CLIENT_LIST": list(windows)}
        )
        self.screensaver = screensaver

    def screen(self):
        return types.SimpleNamespace(root=self.root)

    def intern_atom(self, name):
        return name

    def create_resource_object(self, _kind, wid):
        return self.windows[wid]

    def has_extension(self, name):
        return self.screensaver and name == "MIT-SCREEN-SAVER"


class XError(Exception):
    pass


FAKE_XLIB = types.SimpleNamespace(
    X=types.SimpleNamespace(AnyPropertyType=0),
    error=types.SimpleNamespace(XError=XError),
)


class ListSink:
    def __init__(self) -> None:
        self.events: dict[str, dict] = {}

    def add(self, payload: dict) -> str:
        cid = f"e{len(self.events)}"
        self.events[cid] = payload
        return cid

    def update(self, client_event_id: str, payload: dict) -> None:
        self.events[client_event_id] = payload


class FakeProcesses:
    def running_processes(self) -> list[ProcessInfo]:
        return [ProcessInfo(pid=10, name="bash"), ProcessInfo(pid=11, name="firefox")]


# ---------- the factory picks the adapter by sys.platform ----------


def test_factory_picks_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz([]))
    monkeypatch.setitem(sys.modules, "AppKit", fake_appkit(1, "Finder"))
    providers = base.make_providers()
    assert providers.name == "macos"
    assert isinstance(providers.window, macos.MacActiveWindowProvider)
    assert isinstance(providers.idle, macos.MacIdleProvider)


def test_factory_picks_linux_x11(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        linux,
        "build_providers",
        lambda env=None: linux.providers_from(FakeDisplay({}, 0), FAKE_XLIB),
    )
    providers = base.make_providers()
    assert providers.name == "linux-x11"
    assert isinstance(providers.window, linux.X11ActiveWindowProvider)


def test_factory_picks_linux_wayland(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("DISPLAY", ":0")  # XWayland: still not trusted
    providers = base.make_providers()
    assert providers.name == "linux-wayland" and providers.degraded


@pytest.mark.skipif(sys.platform != "win32", reason="needs pywin32")
def test_factory_picks_windows(monkeypatch):
    from monitor_agent.collector import windows

    providers = base.make_providers("win32")
    assert providers.name == "windows"
    assert isinstance(providers.window, windows.WindowsActiveWindowProvider)


def test_factory_unknown_platform_degrades(monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd14")
    providers = base.make_providers()
    assert providers.degraded and isinstance(providers.idle, NoIdle)
    assert "processes and shell history only" in providers.notices[0]


def test_macos_without_pyobjc_degrades_not_crashes(monkeypatch):
    monkeypatch.setitem(sys.modules, "Quartz", None)  # import raises ImportError
    providers = macos.build_providers()
    assert providers.degraded and "pyobjc" in providers.notices[0]


# ---------- macOS adapter ----------


def test_macos_reads_front_window_title_and_idle(monkeypatch):
    monkeypatch.setattr(macos, "_process_name", lambda pid, fb: fb)
    windows = [
        {"kCGWindowOwnerPID": 99, "kCGWindowLayer": 25, "kCGWindowName": "menu bar"},
        {
            "kCGWindowOwnerPID": 42,
            "kCGWindowLayer": 0,
            "kCGWindowName": "notes.md - Code",
        },
        {"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0, "kCGWindowName": "older window"},
        {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0},
    ]
    p = macos.providers_from(fake_appkit(42, "Code"), fake_quartz(windows, idle=12.5))
    info = p.window.get_active_window()
    assert (info.app_name, info.title, info.pid) == ("Code", "notes.md - Code", 42)
    assert p.idle.idle_seconds() == 12.5
    assert p.visible_window_pids() == {42, 7}
    assert p.notices == []


def test_macos_missing_screen_recording_gives_guidance_and_keeps_app(monkeypatch):
    monkeypatch.setattr(macos, "_process_name", lambda pid, fb: fb)
    # Without the permission macOS leaves kCGWindowName out.
    windows = [{"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0}]
    p = macos.providers_from(fake_appkit(42, "Safari"), fake_quartz(windows, False))
    assert any("Privacy & Security > Screen Recording" in n for n in p.notices)
    info = p.window.get_active_window()
    assert info.app_name == "Safari" and info.title == ""
    assert not p.degraded  # focus time per app is still recorded


# ---------- Linux adapter ----------


def test_x11_reads_ewmh_active_window_and_screensaver_idle(monkeypatch):
    monkeypatch.setattr(linux, "_process_name", lambda pid, fb: f"pid{pid}")
    win = FakeXWindow(
        {"_NET_WM_NAME": b"Monitor \xe2\x80\x94 Firefox", "_NET_WM_PID": [314]}
    )
    other = FakeXWindow({"_NET_WM_PID": [271]})
    p = linux.providers_from(FakeDisplay({5: win, 6: other}, active=5), FAKE_XLIB)
    info = p.window.get_active_window()
    assert (info.app_name, info.title, info.pid) == ("pid314", "Monitor — Firefox", 314)
    assert p.idle.idle_seconds() == 4.5
    assert p.visible_window_pids() == {314, 271}


def test_x11_no_active_window_and_wm_name_fallback(monkeypatch):
    monkeypatch.setattr(linux, "_process_name", lambda pid, fb: fb)
    win = FakeXWindow({}, wm_name="xterm", wm_class=("xterm", "XTerm"))
    p = linux.providers_from(FakeDisplay({5: win}, active=0), FAKE_XLIB)
    assert p.window.get_active_window() is None
    p = linux.providers_from(FakeDisplay({5: win}, active=5), FAKE_XLIB)
    info = p.window.get_active_window()
    assert (info.app_name, info.title) == ("XTerm", "xterm")


def test_x11_without_screensaver_extension_has_no_idle():
    p = linux.providers_from(FakeDisplay({}, 0, screensaver=False), FAKE_XLIB)
    assert isinstance(p.idle, NoIdle) and "MIT-SCREEN-SAVER" in p.notices[0]


@pytest.mark.parametrize(
    ("env", "kind"),
    [
        ({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}, "wayland"),
        ({"WAYLAND_DISPLAY": "wayland-0"}, "wayland"),
        ({"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}, "x11"),
        ({"DISPLAY": ":1"}, "x11"),
        ({}, "none"),
    ],
)
def test_session_detection(env, kind):
    assert linux.session_kind(env) == kind


def test_wayland_message_is_clear():
    p = linux.build_providers({"XDG_SESSION_TYPE": "wayland"})
    assert isinstance(p.window, NoActiveWindow)
    assert "Wayland" in p.notices[0] and "still logged" in p.notices[0]


def test_wayland_still_logs_processes(monkeypatch):
    """No focused window on Wayland, but process events keep coming."""
    providers = linux.build_providers({"XDG_SESSION_TYPE": "wayland"})
    monkeypatch.setattr(
        "monitor_agent.collector.processes.PsutilProcessProvider",
        lambda _visible: FakeProcesses(),
    )
    sink = ListSink()
    collector = loop.build_collector(sink, providers)
    collector.poll()
    collector.poll()
    sources = [e["source"] for e in sink.events.values()]
    assert sources.count("process") == 2
    assert "window" not in sources and "idle" not in sources
    names = {e["app_name"] for e in sink.events.values()}
    assert names == {"bash", "firefox"}


# ---------- one agent per buffer + stop (POSIX) ----------


@pytest.mark.skipif(sys.platform == "win32", reason="fcntl is POSIX-only")
def test_posix_single_instance_and_stop(tmp_path):
    from monitor_agent.collector import posix

    key = str(tmp_path / "agent_state.db")
    first = posix.PosixAgentInstance(key)
    second = posix.PosixAgentInstance(key)
    try:
        assert not first.already_running and second.already_running
    finally:
        second.close()
        first.close()
    assert posix.request_stop(key) is False


# ---------- zsh / bash history ----------


def epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def test_zsh_extended_history_timestamps():
    data = (
        f": {epoch(T0)}:0;git status\n"
        f": {epoch(T0) + 5}:2;echo one\\\ntwo\n"  # multi-line command
        "plain command without timestamp\n"
        f": {epoch(T0) + 9}:0;half written"
    ).encode()
    commands, consumed = sh.ZshHistory().parse(data)
    assert [c.text for c in commands] == [
        "git status",
        "echo one\ntwo",
        "plain command without timestamp",
    ]
    assert commands[0].at == T0
    assert commands[1].at == T0 + timedelta(seconds=5)
    assert commands[2].at is None  # falls back to read time
    assert consumed == data.rindex(b"\n") + 1  # the partial line waits


def test_zsh_metafied_bytes_are_decoded():
    # zsh stores "é" (c3 a9) with a9 metafied as 0x83, 0xa9 ^ 0x20 = 0x89.
    raw = b": 1765962000:0;echo caf\xc3\x83\x89\n"
    [cmd], _ = sh.ZshHistory().parse(raw)
    assert cmd.text == "echo café"


def test_bash_histtimeformat_and_plain_lines():
    data = f"#{epoch(T0)}\nls -la\nplain\n#{epoch(T0) + 60}\n".encode()
    commands, consumed = sh.BashHistory().parse(data)
    assert [(c.text, c.at) for c in commands] == [("ls -la", T0), ("plain", None)]
    assert consumed == data.index(b"plain\n") + len(b"plain\n")  # dangling "#..." waits


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


def terminal_events(db: Path) -> list[dict]:
    return [
        e for e in reversed(buffer.recent_events(1000, db)) if e["source"] == "terminal"
    ]


def test_zsh_ingest_uses_history_times_redacts_and_dedups(db, tmp_path):
    hist = tmp_path / ".zsh_history"
    hist.write_bytes(f": {epoch(T0) - 3600}:0;typed before login\n".encode())
    source = sh.ZshHistory(path=hist)
    assert sh.ingest(source, LOGGED_IN, True, db, now=T0) == 0  # tracking starts

    with hist.open("ab") as f:
        f.write(f": {epoch(T0) + 30}:0;export API_TOKEN=abc123secretvalue\n".encode())
        f.write(b"no timestamp here\n")
    later = T0 + timedelta(seconds=60)
    assert sh.ingest(source, LOGGED_IN, True, db, now=later) == 2
    assert sh.ingest(source, LOGGED_IN, True, db, now=later) == 0  # no duplicates

    first, second = terminal_events(db)
    assert first["app_name"] == "zsh"
    assert first["start_ts"] == (T0 + timedelta(seconds=30)).isoformat()
    assert first["extra"]["time"] == "history"
    assert "abc123secretvalue" not in first["title"]
    assert second["start_ts"] == later.isoformat()
    assert second["extra"]["time"] == "ingested"


def test_bash_lines_written_late_but_typed_before_login_are_dropped(db, tmp_path):
    """bash writes history when a shell exits: a shell opened before login can
    flush older commands after tracking started."""
    hist = tmp_path / ".bash_history"
    hist.write_bytes(b"")
    source = sh.BashHistory(path=hist)
    sh.ingest(source, LOGGED_IN, True, db, now=T0)  # tracking starts at T0
    hist.write_bytes(
        f"#{epoch(T0) - 600}\nssh old-box\n#{epoch(T0) + 20}\nmake test\n".encode()
    )
    assert sh.ingest(source, LOGGED_IN, True, db, now=T0 + timedelta(minutes=1)) == 1
    [event] = terminal_events(db)
    assert event["title"] == "make test" and event["app_name"] == "bash"


def test_terminal_logging_off_reads_nothing_on_unix_shells(db, tmp_path):
    hist = tmp_path / ".zsh_history"
    hist.write_bytes(b"ls\n")
    source = sh.ZshHistory(path=hist)
    assert sh.ingest(source, LOGGED_IN, False, db, now=T0) == 0
    hist.write_bytes(b"ls\npwd\n")
    assert sh.ingest(source, LOGGED_IN, False, db, now=T0) == 0
    assert terminal_events(db) == []


def test_default_sources_per_platform(monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/zsh")
    assert [s.name for s in sh.default_sources("win32")] == ["powershell"]
    assert [s.name for s in sh.default_sources("darwin")] == ["zsh", "bash"]
    assert [s.name for s in sh.default_sources("linux")] == ["zsh", "bash"]
