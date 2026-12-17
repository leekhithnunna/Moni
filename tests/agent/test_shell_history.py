"""Phase 4 shell-history tests. The history file is a temp file the test writes
to; the buffer is a real SQLite file. Run with the agent venv: pytest tests/agent"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from monitor_agent import buffer
from monitor_agent.config import _flag
from monitor_agent.gate import RecordingDecision
from monitor_agent.ingest import shell_history as sh

LOGGED_IN = RecordingDecision(True, "alice")
LOGGED_OUT = RecordingDecision(False, None)
# Built at runtime so no token-shaped literal is committed (push protection).
FAKE_GH_TOKEN = "ghp" + "_" + "abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


@pytest.fixture
def hist(tmp_path: Path) -> Path:
    path = tmp_path / "ConsoleHost_history.txt"
    path.write_bytes(b"old-command-before-consent\r\n")
    return path


def append(path: Path, text: str) -> None:
    with path.open("ab") as f:
        f.write(text.encode("utf-8"))


def raw_rows(db: Path) -> list[dict]:
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT payload, owner FROM pending_events ORDER BY created_at, rowid"
        ).fetchall()
    finally:
        con.close()
    return [{**json.loads(p), "_owner": o} for p, o in rows]


def run(source, db, decision=LOGGED_IN, enabled=True) -> int:
    return sh.ingest(source, decision, enabled=enabled, db_path=db)


@pytest.fixture
def started(db: Path, hist: Path):
    """A source whose tracking began at login (existing history skipped)."""
    source = sh.PowerShellHistory(path=hist)
    assert run(source, db) == 0
    return source


# ---- required tests ----


def test_secret_in_command_is_redacted(db, hist, started):
    append(hist, "git clone https://bob:hunter2pass@example.com/r.git\r\n")
    append(hist, f"$env:GITHUB_TOKEN = '{FAKE_GH_TOKEN}'\r\n")
    append(hist, "mysql -u root --password=S3cretPw!\r\n")
    assert run(started, db) == 3
    blob = json.dumps(raw_rows(db))  # everything stored, as written to the DB
    for secret in ("hunter2pass", FAKE_GH_TOKEN, "S3cretPw!"):
        assert secret not in blob
    assert "[REDACTED]" in blob


def test_ingesting_twice_does_not_duplicate(db, hist, started):
    append(hist, "ls\r\ncd src\r\n")
    assert run(started, db) == 2
    assert run(started, db) == 0
    append(hist, "git status\r\n")
    assert run(started, db) == 1
    titles = [e["title"] for e in raw_rows(db)]
    assert titles == ["ls", "cd src", "git status"]


def test_terminal_logging_off_records_nothing(db, hist):
    source = sh.PowerShellHistory(path=hist)
    assert run(source, db, enabled=False) == 0
    append(hist, "typed-while-off\r\n")
    assert run(source, db, enabled=False) == 0
    assert raw_rows(db) == []
    assert buffer.get_ingest_offset(source.key, db) is None  # file never read
    # Turning it back on doesn't pick up what was typed while off.
    assert run(source, db) == 0
    append(hist, "after-on\r\n")
    assert run(source, db) == 1
    assert [e["title"] for e in raw_rows(db)] == ["after-on"]


# ---- behaviour ----


def test_event_shape(db, hist, started):
    append(hist, "python -m pytest\r\n")
    run(started, db)
    (event,) = raw_rows(db)
    assert event["source"] == "terminal"
    assert event["app_name"] == "powershell"
    assert event["end_ts"] is None and event["duration_sec"] is None
    assert event["extra"]["time"] == "ingested"
    assert event["_owner"] == "alice"


def test_first_run_skips_existing_history(db, hist, started):
    assert raw_rows(db) == []
    state = buffer.get_ingest_offset(started.key, db)
    assert state.active and state.offset == hist.stat().st_size


def test_logged_out_commands_are_never_recorded(db, hist, started):
    append(hist, "while-in\r\n")
    run(started, db)
    run(started, db, decision=LOGGED_OUT)
    append(hist, "while-out\r\n")
    run(started, db, decision=LOGGED_OUT)
    run(started, db)  # login again: resumes from the end
    append(hist, "back-in\r\n")
    run(started, db)
    assert [e["title"] for e in raw_rows(db)] == ["while-in", "back-in"]


def test_partial_last_line_waits(db, hist, started):
    append(hist, "half-typ")
    assert run(started, db) == 0
    append(hist, "ed\r\n")
    assert run(started, db) == 1
    assert raw_rows(db)[0]["title"] == "half-typed"


def test_backtick_multiline_joined(db, hist, started):
    append(hist, "Get-ChildItem `\r\n")
    assert run(started, db) == 0  # continuation not finished yet
    append(hist, "  -Recurse\r\n")
    assert run(started, db) == 1
    assert raw_rows(db)[0]["title"] == "Get-ChildItem \n  -Recurse"


def test_rewritten_file_no_duplicates(db, hist, started):
    kept = "".join(f"command number {i}\r\n" for i in range(10))  # > 64 bytes
    append(hist, kept)
    assert run(started, db) == 10
    # PSReadLine trims old lines (it keeps ~4096): the file is rewritten without its head.
    hist.write_bytes(kept.encode())
    append(hist, "three\r\n")
    assert run(started, db) == 1
    titles = [e["title"] for e in raw_rows(db)]
    assert len(titles) == 11 and titles[-2:] == ["command number 9", "three"]


def test_replaced_file_skips_to_end(db, hist, started):
    append(hist, "one\r\n")
    run(started, db)
    hist.write_bytes(b"totally\r\ndifferent\r\n")
    assert run(started, db) == 0
    append(hist, "new\r\n")
    assert run(started, db) == 1
    assert [e["title"] for e in raw_rows(db)] == ["one", "new"]


def test_missing_file_is_fine(db, tmp_path):
    source = sh.PowerShellHistory(path=tmp_path / "nope.txt")
    assert run(source, db) == 0


def test_no_source_and_stubs():
    assert sh.ingest(None, LOGGED_IN) == 0
    with pytest.raises(NotImplementedError):
        sh.bash_history().parse(b"ls\n")
    with pytest.raises(NotImplementedError):
        sh.zsh_history().parse(b"ls\n")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("on", True),
        ("1", True),
        ("true", True),
        ("off", False),
        ("0", False),
        ("no", False),
    ],
)
def test_flag_parsing(value, expected):
    assert _flag(value) is expected
