"""Phase 2A agent tests: consent gate, login/token storage, sync. The server is
faked with httpx.MockTransport. Run with the agent venv: pytest tests/agent"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from monitor_agent import auth, buffer, consent, sync
from monitor_agent.collector.loop import decide_recording


def fake_jwt(exp_offset: float = 3600) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'HS256'})}.{b64({'sub': '1', 'exp': time.time() + exp_offset})}.sig"


class FakeServer:
    """Records POST /events bodies; behaviour per call is configurable."""

    def __init__(self) -> None:
        self.uploads: list[list[dict]] = []
        self.on_events: Callable[[list[dict]], httpx.Response] = (
            lambda _b: httpx.Response(200, json={"accepted": len(_b)})
        )
        self.token = fake_jwt()

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            body = json.loads(request.content)
            if body["password"] != "pw":
                return httpx.Response(
                    401, json={"detail": "Invalid username or password"}
                )
            return httpx.Response(200, json={"token": self.token, "role": "user"})
        if request.url.path == "/auth/logout":
            return httpx.Response(204)
        if request.url.path == "/events":
            body = json.loads(request.content)
            self.uploads.append(body)
            return self.on_events(body)
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


def logged_in(db: Path, server: FakeServer, username: str = "alice") -> None:
    buffer.set_consent(True, db)
    auth.login(username, "pw", client=server.client(), db_path=db)


def ev(name: str = "Code.exe") -> dict:
    return {
        "source": "window",
        "app_name": name,
        "title": "t",
        "start_ts": "2026-12-17T09:00:00+00:00",
        "end_ts": "2026-12-17T09:00:05+00:00",
        "duration_sec": 5,
    }


# ---------- consent + login ----------


def test_login_refused_without_consent(db, server):
    with pytest.raises(auth.AuthError, match="consent"):
        auth.login("alice", "pw", client=server.client(), db_path=db)
    assert not buffer.is_logged_in(db)


def test_login_stores_protected_token_and_logout_clears_it(db, server):
    logged_in(db, server)
    state = buffer.get_state(db)
    assert state["is_logged_in"] == 1 and state["username"] == "alice"
    assert server.token not in state["token"]  # never stored as plain text on Windows
    assert auth.current_session(db) == ("alice", server.token)

    auth.logout(client=server.client(), db_path=db)
    state = buffer.get_state(db)
    assert state["is_logged_in"] == 0 and state["token"] is None


def test_bad_password_stays_logged_out(db, server):
    buffer.set_consent(True, db)
    with pytest.raises(auth.AuthError, match="Invalid"):
        auth.login("alice", "nope", client=server.client(), db_path=db)
    assert not buffer.is_logged_in(db)


def test_expired_token_logs_out_locally(db, server):
    server.token = fake_jwt(exp_offset=-10)
    logged_in(db, server)
    assert auth.current_session(db) is None
    assert not buffer.is_logged_in(db)


def test_withdrawing_consent_logs_out_and_stops_recording(db, server):
    logged_in(db, server)
    assert decide_recording(False, db).record
    consent.withdraw(db)
    assert not buffer.is_logged_in(db)
    assert not decide_recording(True, db).record


# ---------- sync ----------


def test_sync_uploads_only_logged_in_users_events(db, server):
    logged_in(db, server)
    mine = buffer.add_event(ev("mine.exe"), db, owner="alice")
    buffer.add_event(ev("bob.exe"), db, owner="bob")
    buffer.add_event(ev("forced.exe"), db, owner=None)  # --force test data

    assert sync.sync_once(server.client(), db) == 1
    [[uploaded]] = server.uploads
    assert uploaded["client_event_id"] == mine and uploaded["app_name"] == "mine.exe"
    assert buffer.get_unsynced("alice", db_path=db) == []
    assert len(buffer.get_unsynced("bob", db_path=db)) == 1


def test_nothing_syncs_while_logged_out(db, server):
    buffer.add_event(ev(), db, owner="alice")
    assert sync.sync_once(server.client(), db) == 0
    assert server.uploads == []


def test_closed_event_is_requeued_and_resent(db, server):
    logged_in(db, server)
    opened = {
        **ev("chrome.exe"),
        "source": "process",
        "end_ts": None,
        "duration_sec": None,
    }
    cid = buffer.add_event(opened, db, owner="alice")
    sync.sync_once(server.client(), db)

    buffer.update_event(
        cid, {**opened, "end_ts": "2026-12-17T09:10:00+00:00", "duration_sec": 600}, db
    )
    assert sync.sync_once(server.client(), db) == 1
    assert server.uploads[-1][0]["client_event_id"] == cid
    assert server.uploads[-1][0]["duration_sec"] == 600


def test_update_during_upload_is_not_lost(db, server):
    logged_in(db, server)
    opened = {
        **ev("chrome.exe"),
        "source": "process",
        "end_ts": None,
        "duration_sec": None,
    }
    cid = buffer.add_event(opened, db, owner="alice")
    closed = {**opened, "end_ts": "2026-12-17T09:10:00+00:00", "duration_sec": 600}

    def close_mid_upload(body: list[dict]) -> httpx.Response:
        if (
            len(server.uploads) == 1
        ):  # the process exits while the open copy is in flight
            buffer.update_event(cid, closed, db)
        return httpx.Response(200, json={"accepted": len(body)})

    server.on_events = close_mid_upload
    sync.sync_once(server.client(), db)
    # The open copy's success must not mark the newer closed copy as synced.
    [pending] = buffer.get_unsynced("alice", db_path=db)
    assert json.loads(pending.payload_json)["duration_sec"] == 600
    sync.sync_once(server.client(), db)
    assert server.uploads[-1][0]["duration_sec"] == 600
    assert buffer.get_unsynced("alice", db_path=db) == []


def test_401_logs_agent_out(db, server):
    logged_in(db, server)
    buffer.add_event(ev(), db, owner="alice")
    server.on_events = lambda _b: httpx.Response(401, json={"detail": "Session ended"})
    with pytest.raises(sync.SyncStopped):
        sync.sync_once(server.client(), db)
    assert not buffer.is_logged_in(db)
    assert len(buffer.get_unsynced("alice", db_path=db)) == 1  # kept for next login


def test_server_down_keeps_events_queued(db, server):
    logged_in(db, server)
    buffer.add_event(ev(), db, owner="alice")

    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    with pytest.raises(httpx.ConnectError):
        sync.sync_once(httpx.Client(transport=httpx.MockTransport(boom)), db)
    assert len(buffer.get_unsynced("alice", db_path=db)) == 1


def test_one_bad_event_does_not_block_the_queue(db, server):
    logged_in(db, server)
    good = buffer.add_event(ev("good.exe"), db, owner="alice")
    bad = buffer.add_event(ev("bad.exe"), db, owner="alice")

    def reject_bad(body: list[dict]) -> httpx.Response:
        if any(e["app_name"] == "bad.exe" for e in body):
            return httpx.Response(422, json={"detail": "invalid"})
        return httpx.Response(200, json={"accepted": len(body)})

    server.on_events = reject_bad
    assert sync.sync_once(server.client(), db) == 1
    statuses = {
        e["client_event_id"]: e["sync_status"] for e in buffer.recent_events(10, db)
    }
    assert statuses == {good: buffer.SYNC_DONE, bad: buffer.SYNC_REJECTED}
