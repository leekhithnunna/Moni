"""Phase 1 collector tests. The providers and clock are fakes; the buffer is a
real SQLite file in a temp dir. Run with the agent venv: pytest tests/agent"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from monitor_agent import buffer, sqlite_util
from monitor_agent.collector.base import ProcessInfo, WindowInfo
from monitor_agent.collector.loop import (
    BufferSink,
    Collector,
    decide_recording,
    format_report,
)
from monitor_agent.redact import redact

T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)
IDLE_THRESHOLD = 60


class FakeClock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeWindows:
    def __init__(self) -> None:
        self.current: WindowInfo | None = None

    def get_active_window(self) -> WindowInfo | None:
        return self.current


class FakeIdle:
    def __init__(self) -> None:
        self.seconds = 0.0

    def idle_seconds(self) -> float:
        return self.seconds


class FakeProcesses:
    def __init__(self) -> None:
        self.procs: list[ProcessInfo] = []

    def running_processes(self) -> list[ProcessInfo]:
        return list(self.procs)


EDITOR = WindowInfo(app_name="Code.exe", title="loop.py - Monitor", pid=100)
BROWSER = WindowInfo(app_name="chrome.exe", title="Docs - Chrome", pid=200)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


@pytest.fixture
def rig(db: Path):
    clock, windows, idle, procs = (
        FakeClock(),
        FakeWindows(),
        FakeIdle(),
        FakeProcesses(),
    )
    collector = Collector(
        windows, idle, procs, BufferSink(db), IDLE_THRESHOLD, clock=clock
    )
    return collector, clock, windows, idle, procs


def events(db: Path, source: str) -> list[dict]:
    return [
        e for e in reversed(buffer.recent_events(1000, db)) if e["source"] == source
    ]


def test_focus_change_produces_one_closed_event_with_correct_duration(rig, db):
    collector, clock, windows, _, _ = rig

    windows.current = EDITOR
    collector.poll()  # editor gains focus at T0
    for _ in range(5):  # still the editor: nothing written
        clock.advance(2)
        collector.poll()
    assert events(db, "window") == []

    clock.advance(2)  # T0 + 12s
    windows.current = BROWSER
    collector.poll()  # focus moves -> editor event closes

    [ev] = events(db, "window")
    assert ev["app_name"] == "Code.exe"
    assert ev["title"] == "loop.py - Monitor"
    assert ev["start_ts"] == T0.isoformat()
    assert ev["end_ts"] == (T0 + timedelta(seconds=12)).isoformat()
    assert ev["duration_sec"] == 12


def test_title_change_in_same_app_is_a_focus_change(rig, db):
    collector, clock, windows, _, _ = rig
    windows.current = BROWSER
    collector.poll()
    clock.advance(4)
    windows.current = WindowInfo("chrome.exe", "Mail - Chrome", 200)
    collector.poll()
    [ev] = events(db, "window")
    assert ev["title"] == "Docs - Chrome" and ev["duration_sec"] == 4


def test_idle_closes_focus_at_last_input_and_logs_gap(rig, db):
    collector, clock, windows, idle, _ = rig
    windows.current = EDITOR
    collector.poll()  # T0

    clock.advance(100)  # user stopped typing at T0+30, so 70s idle
    idle.seconds = 70
    collector.poll()
    [ev] = events(db, "window")
    assert ev["duration_sec"] == 30  # ends when input stopped, not when noticed

    clock.advance(50)  # still idle: nothing new
    idle.seconds = 120
    collector.poll()
    assert len(events(db, "window")) == 1 and events(db, "idle") == []

    clock.advance(2)  # input resumes at T0+152
    idle.seconds = 0
    collector.poll()
    [gap] = events(db, "idle")
    assert gap["start_ts"] == (T0 + timedelta(seconds=30)).isoformat()
    assert gap["duration_sec"] == 122


def test_process_logged_once_then_closed_on_exit(rig, db):
    collector, clock, _windows, _, procs = rig
    procs.procs = [ProcessInfo(1, "chrome.exe"), ProcessInfo(2, "chrome.exe")]
    for _ in range(5):
        collector.poll()
        clock.advance(2)
    [ev] = events(db, "process")  # deduped across polls and instances
    assert ev["app_name"] == "chrome.exe" and ev["end_ts"] is None

    procs.procs = []
    collector.poll()  # T0 + 10
    [ev] = events(db, "process")
    assert ev["duration_sec"] == 10 and ev["end_ts"] is not None
    assert ev["synced"] is False


def test_stop_flushes_open_window_and_processes(rig, db):
    collector, clock, windows, _, procs = rig
    windows.current = EDITOR
    procs.procs = [ProcessInfo(1, "Code.exe")]
    collector.poll()
    clock.advance(8)
    collector.stop()
    assert events(db, "window")[0]["duration_sec"] == 8
    assert events(db, "process")[0]["duration_sec"] == 8


def test_logged_out_records_nothing_unless_forced(db):
    assert buffer.get_state(db)["is_logged_in"] == 0
    # No consent: nothing at all, even with --force.
    assert decide_recording(force=False, db_path=db).record is False
    assert decide_recording(force=True, db_path=db).record is False
    buffer.set_consent(True, db)
    assert decide_recording(force=False, db_path=db).record is False
    forced = decide_recording(force=True, db_path=db)
    assert forced.record is True and forced.owner is None  # local-only test data


def test_window_titles_are_redacted(rig, db):
    collector, clock, windows, _, _ = rig
    windows.current = WindowInfo("chrome.exe", "https://x.io/cb?code=abc123&state=1", 1)
    collector.poll()
    clock.advance(2)
    windows.current = None
    collector.poll()
    [ev] = events(db, "window")
    assert "abc123" not in ev["title"]


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2",
        "Authorization: Bearer abcdefghijklmnop",
        "key sk-ant-REDACTME0123456789abcdef",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sflKxwRJSMeKKF2QT4fwpM",
    ],
)
def test_redact_strips_secrets(text):
    out = redact(text)
    assert "[REDACTED]" in out
    for secret in ("hunter2", "abcdefghijklmnop", "REDACTME", "sflKxwRJ"):
        assert secret not in out


def test_redact_leaves_normal_titles_alone():
    title = "Password manager settings - Visual Studio Code"
    assert redact(title) == title


def test_backup_keeps_last_n(db, tmp_path):
    backups = tmp_path / "backups"
    for i in range(4):
        target = sqlite_util.backup_database(db, backups, keep=2, busy_timeout_ms=1000)
        assert target is not None
        # Distinct names without sleeping across seconds.
        target.rename(backups / f"agent_state-20260101-00000{i}.db")
    sqlite_util.backup_database(db, backups, keep=2, busy_timeout_ms=1000)
    assert len(list(backups.glob("agent_state-*.db"))) == 2


def test_connection_pragmas(db):
    with buffer.connect(db) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_report_formats_rows():
    out = format_report(
        [
            {
                "source": "window",
                "app_name": "Code.exe",
                "title": "x",
                "start_ts": T0.isoformat(),
                "duration_sec": 75,
            }
        ]
    )
    assert "Code.exe" in out and "1m 15s" in out


def test_process_visible_window_flag_is_set_and_sticky(rig, db):
    collector, clock, _windows, _, procs = rig
    procs.procs = [ProcessInfo(1, "Notion.exe"), ProcessInfo(2, "Helper.exe")]
    collector.poll()
    flags = {
        e["app_name"]: e["extra"]["has_visible_window"] for e in events(db, "process")
    }
    assert flags == {"Notion.exe": False, "Helper.exe": False}

    clock.advance(
        2
    )  # Notion opens its window: the open event is updated, not duplicated
    procs.procs = [
        ProcessInfo(1, "Notion.exe", has_visible_window=True),
        ProcessInfo(2, "Helper.exe"),
    ]
    collector.poll()
    clock.advance(2)  # window closed again: flag stays true
    procs.procs = [ProcessInfo(1, "Notion.exe"), ProcessInfo(2, "Helper.exe")]
    collector.poll()

    by_app = {e["app_name"]: e for e in events(db, "process")}
    assert len(events(db, "process")) == 2
    assert by_app["Notion.exe"]["extra"]["has_visible_window"] is True
    assert by_app["Helper.exe"]["extra"]["has_visible_window"] is False
    with buffer.connect(db) as conn:
        updated = conn.execute(
            "SELECT updated_at FROM pending_events WHERE client_event_id = ?",
            (by_app["Notion.exe"]["client_event_id"],),
        ).fetchone()[0]
    assert updated is not None
