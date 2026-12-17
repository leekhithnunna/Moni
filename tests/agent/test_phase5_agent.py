"""Phase 5A agent tests: HTTPS trust settings, noticing a force-logout, the
background (no console) consent/login gate, and the single-instance/stop signal.
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import dataclasses
import ssl
import sys
from pathlib import Path

import certifi
import httpx
import pytest
from test_agent_sync import FakeServer, ev, fake_jwt, logged_in

from monitor_agent import auth, buffer, config, net, sync
from monitor_agent.collector import loop


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "agent_state.db"
    buffer.init_db(path)
    return path


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


# ---------- HTTPS trust ----------


def test_client_always_verifies_certificates(monkeypatch):
    monkeypatch.setattr(
        config, "settings", dataclasses.replace(config.settings, ca_file=None)
    )
    ctx = net.ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_extra_ca_file_is_trusted(monkeypatch):
    ca = Path(certifi.where())  # any valid PEM bundle stands in for ca.pem
    monkeypatch.setattr(
        config, "settings", dataclasses.replace(config.settings, ca_file=ca)
    )
    before = ssl.create_default_context().cert_store_stats()["x509_ca"]
    ctx = net.ssl_context()
    assert ctx.cert_store_stats()["x509_ca"] > before
    assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_missing_ca_file_fails_loudly(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config,
        "settings",
        dataclasses.replace(config.settings, ca_file=tmp_path / "ca.pem"),
    )
    with pytest.raises(FileNotFoundError, match="MONITOR_CA_FILE"):
        net.make_client()


def test_login_reports_tls_setup_problem(monkeypatch, db):
    buffer.set_consent(True, db)

    def broken() -> httpx.Client:
        raise FileNotFoundError("MONITOR_CA_FILE not found: x")

    monkeypatch.setattr(net, "make_client", broken)
    with pytest.raises(auth.AuthError, match="TLS setup failed"):
        auth.login("alice", "pw", db_path=db)
    assert not buffer.is_logged_in(db)


# ---------- force-logout is noticed even with nothing to upload ----------


def with_me(server: FakeServer, status: int) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/me":
            server.me_calls = getattr(server, "me_calls", 0) + 1
            return httpx.Response(status, json={})
        return server.handler(request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_revoked_login_stops_recording_with_empty_queue(db, server):
    logged_in(db, server)
    with pytest.raises(sync.SyncStopped):
        sync.sync_once(with_me(server, 401), db)
    assert not buffer.is_logged_in(db)
    assert not loop.decide_recording(db_path=db).record


def test_live_login_check_keeps_recording(db, server):
    logged_in(db, server)
    assert sync.sync_once(with_me(server, 200), db) == 0
    assert server.me_calls == 1
    assert buffer.is_logged_in(db)


def test_login_check_offline_is_harmless(db, server):
    logged_in(db, server)

    def offline(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    # Nothing queued: no upload, and the failed check neither raises nor logs out.
    assert sync.sync_once(httpx.Client(transport=httpx.MockTransport(offline)), db) == 0
    assert buffer.is_logged_in(db)


def test_no_login_check_when_events_were_uploaded(db, server):
    logged_in(db, server)
    buffer.add_event(ev(), db, owner="alice")
    assert sync.sync_once(with_me(server, 401), db) == 1  # the upload proves the login
    assert getattr(server, "me_calls", 0) == 0


# ---------- background (no console) gate ----------


@pytest.fixture
def default_db(monkeypatch, db):
    """Point the agent's default buffer path at the temp DB (the loop uses defaults)."""
    monkeypatch.setattr(
        buffer, "settings", dataclasses.replace(buffer.settings, token_store=db)
    )
    return db


@pytest.fixture
def fake_gui(monkeypatch):
    from monitor_agent import gui

    calls: dict = {"consent": 0, "login": 0}
    answers = {"consent": True, "login": None}  # login: (username, password) or None

    def ask_consent(notice: str) -> bool:
        calls["consent"] += 1
        assert "ADMIN CAN SEE" in notice  # the full notice is shown
        return answers["consent"]

    def ask_login(default_username, try_login, try_register=None) -> bool:
        calls["login"] += 1
        if answers["login"] is None:
            return False  # "Not now"
        return try_login(*answers["login"]) is None

    monkeypatch.setattr(gui, "ask_consent", ask_consent)
    monkeypatch.setattr(gui, "ask_login", ask_login)
    return calls, answers


@pytest.fixture
def fake_login(monkeypatch):
    def login(username: str, password: str, **_kw) -> str:
        if password != "pw":
            raise auth.AuthError("Invalid username or password.")
        buffer.set_logged_in(username.strip().lower(), auth.protect(fake_jwt()))
        return "user"

    monkeypatch.setattr(auth, "login", login)


def test_background_decline_records_nothing_and_exits_cleanly(default_db, fake_gui):
    calls, answers = fake_gui
    answers["consent"] = False
    with pytest.raises(SystemExit) as exc:
        loop._startup_gate(force=False, background=True)
    assert exc.value.code == 0  # Task Scheduler won't restart and ask again
    assert calls == {"consent": 1, "login": 0}
    assert not loop.decide_recording().record


def test_background_consent_then_login_starts_recording(
    default_db, fake_gui, fake_login
):
    calls, answers = fake_gui
    answers["login"] = ("Alice", "pw")
    loop._startup_gate(force=False, background=True)
    assert calls == {"consent": 1, "login": 1}
    decision = loop.decide_recording()
    assert decision.record and decision.owner == "alice"


def test_background_not_now_stays_logged_out(default_db, fake_gui, fake_login):
    calls, _ = fake_gui
    loop._startup_gate(force=False, background=True)  # consents, skips login
    assert calls == {"consent": 1, "login": 1}
    assert not loop.decide_recording().record


def test_background_wrong_password_is_reported_to_the_dialog(default_db, fake_login):
    assert loop._try_login("alice", "nope") == "Invalid username or password."
    assert loop._try_login("", "") == "Enter your username and password."
    assert loop._try_login("alice", "pw") is None


def test_background_already_consented_skips_the_notice(
    default_db, fake_gui, fake_login
):
    calls, answers = fake_gui
    buffer.set_consent(True)
    answers["login"] = ("alice", "pw")
    loop._startup_gate(force=False, background=True)
    assert calls == {"consent": 0, "login": 1}


def test_no_gui_means_nothing_recorded(default_db, monkeypatch):
    from monitor_agent import gui

    def unavailable(*_a):
        raise gui.GuiUnavailable("no display")

    monkeypatch.setattr(gui, "ask_consent", unavailable)
    with pytest.raises(SystemExit):
        loop._startup_gate(force=False, background=True)
    assert not loop.decide_recording().record


def test_console_gate_survives_missing_stdin(default_db, monkeypatch):
    """pythonw without --background: no stdin at all must not crash the gate."""
    monkeypatch.setattr(sys, "stdin", None)
    buffer.set_consent(True)
    loop._startup_gate(force=False, background=False)  # logged out, no prompt
    assert not loop.decide_recording().record


# ---------- single instance + graceful stop (Windows) ----------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows adapter")


@windows_only
def test_second_agent_on_same_buffer_is_refused(tmp_path):
    from monitor_agent.collector.windows import AgentInstance

    key = str(tmp_path / "agent_state.db")
    first = AgentInstance(key)
    second = AgentInstance(key)
    other = AgentInstance(str(tmp_path / "other.db"))
    try:
        assert not first.already_running
        assert second.already_running
        assert not other.already_running
    finally:
        for inst in (second, other, first):
            inst.close()
    again = AgentInstance(key)  # released on close
    assert not again.already_running
    again.close()


@windows_only
def test_stop_request_reaches_the_running_agent(tmp_path):
    from monitor_agent.collector.windows import AgentInstance, request_stop

    key = str(tmp_path / "agent_state.db")
    assert request_stop(key) is False  # nothing running
    inst = AgentInstance(key)
    try:
        assert not inst.stop_requested()
        assert request_stop(key) is True
        assert inst.wait_for_stop(1.0)
    finally:
        inst.close()
    fresh = AgentInstance(key)  # a new run doesn't inherit the old request
    try:
        assert not fresh.stop_requested()
    finally:
        fresh.close()
