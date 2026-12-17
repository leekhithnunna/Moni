"""Phase 3 native-host tests. The browser's stdio is a BytesIO of framed
messages; the gate, idle provider and clock are fakes; the buffer is a real
SQLite file. Run with the agent venv: pytest tests/agent"""

from __future__ import annotations

import io
import json
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from monitor_agent import buffer
from monitor_agent.gate import RecordingDecision
from monitor_agent.ingest import native_host as nh
from monitor_agent.redact import redact_url

T0 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=UTC)
LOGGED_IN = RecordingDecision(True, "alice")
LOGGED_OUT = RecordingDecision(False, None)


class FakeClock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class FakeIdle:
    def __init__(self) -> None:
        self.seconds = 0.0

    def idle_seconds(self) -> float:
        return self.seconds


class DbSink:
    def __init__(self, db: Path) -> None:
        self.db = db

    def add(self, payload: dict, owner: str) -> str:
        return buffer.add_event(payload, self.db, owner=owner)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


@pytest.fixture
def rig(db: Path):
    clock, idle, gate = FakeClock(), FakeIdle(), {"decision": LOGGED_IN}
    tracker = nh.BrowserTracker(
        sink=DbSink(db),
        gate=lambda: gate["decision"],
        idle_provider=idle,
        idle_threshold=60,
        min_event_sec=1,
        clock=clock,
    )
    return tracker, clock, idle, gate


def msg(url: str | None, title: str | None = "Page", at: datetime = T0) -> dict:
    return {
        "browser": "chrome",
        "url": url,
        "title": title,
        "ts": at.timestamp() * 1000,
    }


def stdio(*messages: dict) -> io.BytesIO:
    return io.BytesIO(b"".join(nh.encode_message(m) for m in messages))


def browser_events(db: Path) -> list[dict]:
    return [
        e for e in reversed(buffer.recent_events(1000, db)) if e["source"] == "browser"
    ]


def raw_rows(db: Path) -> str:
    with buffer.connect(db) as conn:
        return json.dumps(
            [tuple(r) for r in conn.execute("SELECT * FROM pending_events")]
        )


# ---------- (a) tab switch -> one closed event with the right duration ----------


def test_tab_switch_yields_one_closed_event_with_correct_duration(rig, db):
    tracker, clock, _, _ = rig
    t_switch = T0 + timedelta(seconds=42)
    clock.now = t_switch  # host clock at the time the second message is read
    nh.serve(
        stdio(
            msg("https://github.com/leek/Moni", "Moni - GitHub", T0),
            msg("https://docs.python.org/3/", "Python docs", t_switch),
        ),
        tracker,
        browser="chrome",
    )
    events = browser_events(db)
    first = events[0]
    assert first["title"] == "Moni - GitHub"
    assert first["app_name"] == "chrome"
    assert first["extra"] == {
        "domain": "github.com",
        "url": "https://github.com/leek/Moni",
    }
    assert first["start_ts"] == T0.isoformat()
    assert first["end_ts"] == t_switch.isoformat()
    assert first["duration_sec"] == 42
    assert first["owner"] == "alice"
    # The second tab was still open at EOF: flushed at "now" = t_switch -> 0s, dropped.
    assert len(events) == 1


# ---------- (b) token query param is redacted before storage ----------


def test_token_query_param_is_redacted_before_storage(rig, db):
    tracker, clock, _, _ = rig
    secret_url = (
        "https://app.example.com/callback?token=s3cr3t-T0KEN-value&user=me#frag"
    )
    clock.now = T0 + timedelta(seconds=5)
    nh.serve(
        stdio(msg(secret_url, "Signed in", T0), msg(None, None, clock.now)),
        tracker,
        browser="edge",
    )
    [event] = browser_events(db)
    assert event["extra"]["url"] == "https://app.example.com/callback"
    assert event["extra"]["domain"] == "app.example.com"
    stored = raw_rows(db)
    for leaked in ("s3cr3t", "token=", "user=me", "frag"):
        assert leaked not in stored


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://u:pw@www.site.com/a?x=1", "https://www.site.com/a"),
        (
            "https://site.com/reset/a8F3kZ9qLm2Xc7Vb1Nd4Wp6Ty0",
            "https://site.com/reset/[REDACTED]",
        ),
        ("file:///C:/Users/me/taxes.pdf", "file:"),
        ("chrome://settings/passwords", "chrome://settings"),
    ],
)
def test_redact_url_cases(url, expected):
    assert redact_url(url).url == expected


def test_secret_in_title_is_redacted(rig, db):
    tracker, _clock, _, _ = rig
    tracker.on_message(
        nh.tab_from_message(
            msg("https://x.io", "key sk-ant-abcdefghijklmnopqrstu"), "chrome"
        ),
        T0,
    )
    tracker.on_message(None, T0 + timedelta(seconds=3))
    [event] = browser_events(db)
    assert "sk-ant" not in event["title"]


# ---------- gating, focus, idle, lifecycle ----------


def test_logged_out_records_nothing(rig, db):
    tracker, clock, _, gate = rig
    gate["decision"] = LOGGED_OUT
    clock.now = T0 + timedelta(seconds=30)
    nh.serve(
        stdio(msg("https://a.com", at=T0), msg("https://b.com", at=clock.now)),
        tracker,
        "chrome",
    )
    assert browser_events(db) == []


def test_logout_mid_tab_closes_it_at_next_tick(rig, db):
    tracker, clock, _, gate = rig
    tracker.on_message(nh.tab_from_message(msg("https://a.com"), "chrome"), T0)
    clock.now = T0 + timedelta(seconds=20)
    gate["decision"] = LOGGED_OUT
    tracker.tick()
    [event] = browser_events(db)
    assert event["duration_sec"] == 20
    clock.now += timedelta(seconds=30)
    tracker.tick()
    assert len(browser_events(db)) == 1  # nothing more while logged out


def test_browser_losing_focus_closes_event(rig, db):
    tracker, _clock, _, _ = rig
    tracker.on_message(nh.tab_from_message(msg("https://a.com"), "chrome"), T0)
    tracker.on_message(None, T0 + timedelta(seconds=9))  # user switched to another app
    [event] = browser_events(db)
    assert event["duration_sec"] == 9 and tracker.open is None


def test_idle_ends_tab_at_last_input_then_resumes(rig, db):
    tracker, clock, idle, _ = rig
    tracker.on_message(nh.tab_from_message(msg("https://a.com"), "chrome"), T0)
    clock.now = T0 + timedelta(seconds=100)
    idle.seconds = 70  # last input at T0 + 30
    tracker.tick()
    [event] = browser_events(db)
    assert event["duration_sec"] == 30

    clock.now += timedelta(seconds=10)
    idle.seconds = 0  # back: same tab is timed again from now
    tracker.tick()
    assert tracker.open is not None and tracker.open.start == clock.now


def test_quick_flicks_are_dropped(rig, db):
    tracker, _, _, _ = rig
    tracker.on_message(nh.tab_from_message(msg("https://a.com"), "chrome"), T0)
    tracker.on_message(
        nh.tab_from_message(msg("https://b.com"), "chrome"),
        T0 + timedelta(milliseconds=300),
    )
    assert browser_events(db) == []


def test_eof_flushes_open_tab(rig, db):
    tracker, clock, _, _ = rig
    clock.now = T0 + timedelta(seconds=15)
    nh.serve(stdio(msg("https://a.com", at=T0)), tracker, "brave")
    [event] = browser_events(db)
    assert event["duration_sec"] == 15 and event["app_name"] == "brave"


# ---------- protocol ----------


def test_protocol_round_trip_and_eof():
    stream = stdio({"a": 1}, {"b": "é"})
    assert nh.read_message(stream) == {"a": 1}
    assert nh.read_message(stream) == {"b": "é"}
    assert nh.read_message(stream) is None


def test_length_prefix_is_little_endian():
    assert nh.encode_message({})[:4] == struct.pack("<I", 2)


@pytest.mark.parametrize(
    "data",
    [
        b"\x05\x00",  # truncated header
        struct.pack("<I", 10) + b"{}",  # truncated body
        struct.pack("<I", nh.MAX_MESSAGE_BYTES + 1),  # too large
        struct.pack("<I", 2) + b"[]",  # not an object
    ],
)
def test_bad_frames_raise(data):
    with pytest.raises(nh.ProtocolError):
        nh.read_message(io.BytesIO(data))


def test_implausible_extension_timestamp_falls_back_to_now():
    assert nh.message_time({"ts": 0}, T0) == T0
    assert nh.message_time({"ts": "x"}, T0) == T0
