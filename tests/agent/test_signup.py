"""New-user sign-up from the agent: auth.register() talks to POST /auth/register,
and the login window's "Create account" flow creates the account and then logs
in. Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import json

import httpx
import pytest

from monitor_agent import __main__ as cli
from monitor_agent import auth, login_flow


def server(status: int, payload: dict, seen: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(status, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_register_posts_the_invite_code():
    seen: list = []
    client = server(
        201, {"user_id": 7, "username": "new@example.com", "role": "user"}, seen
    )
    assert auth.register("New@Example.com", "pw-123456", "code", client=client) == (
        "new@example.com"
    )
    path, body = seen[0]
    assert path == "/auth/register"
    assert body == {
        "username": "New@Example.com",
        "password": "pw-123456",
        "invite_code": "code",
    }


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (403, "Wrong invite code. Ask your admin for the current one."),
        (403, "Registration is off on this server: ask your admin for an account."),
        (409, "User 'alice' already exists."),
        (400, "Password must be at least 8 characters."),
    ],
)
def test_register_shows_the_servers_reason(status, detail):
    with pytest.raises(auth.AuthError, match=detail.split(".")[0]):
        auth.register("x", "y", "z", client=server(status, {"detail": detail}))


def test_register_unreachable_server():
    def down(_request):
        raise httpx.ConnectError("refused")

    client = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(auth.AuthError, match="Can't reach"):
        auth.register("x", "y", "z", client=client)


def test_create_account_then_logs_in(monkeypatch):
    calls = []
    monkeypatch.setattr(
        auth, "register", lambda u, p, c: calls.append(("register", u, c)) or u.lower()
    )
    monkeypatch.setattr(
        login_flow, "try_login", lambda u, p: calls.append(("login", u))
    )
    assert (
        login_flow.try_register("Bob@x.com", "pw-123456", "pw-123456", "code") is None
    )
    assert calls == [("register", "Bob@x.com", "code"), ("login", "bob@x.com")]


def test_create_account_checks_the_form_first(monkeypatch):
    monkeypatch.setattr(auth, "register", lambda *a: pytest.fail("sent a bad form"))
    assert "match" in login_flow.try_register("bob", "pw-123456", "other-pw", "code")
    assert "invite code" in login_flow.try_register("bob", "pw-123456", "pw-123456", "")


def test_create_account_reports_server_errors(monkeypatch):
    def refuse(*_a):
        raise auth.AuthError("Wrong invite code.")

    monkeypatch.setattr(auth, "register", refuse)
    assert (
        login_flow.try_register("bob", "pw-123456", "pw-123456", "x")
        == "Wrong invite code."
    )


def test_login_window_offers_create_account(monkeypatch, tmp_path):
    from monitor_agent import buffer, gui

    db = tmp_path / "agent_state.db"
    buffer.init_db(db)
    buffer.set_consent(True, db)
    seen = {}
    monkeypatch.setattr(login_flow.consent, "has_consented", lambda: True)
    monkeypatch.setattr(login_flow.auth, "current_session", lambda: None)
    monkeypatch.setattr(login_flow.buffer, "get_state", lambda: {"username": None})

    def ask_login(default, try_login, try_register=None):
        seen["register"] = try_register
        return False

    monkeypatch.setattr(gui, "ask_login", ask_login)
    assert login_flow.gui_consent_and_login() is False
    assert seen["register"] is login_flow.try_register


def test_cli_has_signup(capsys):
    assert "signup" in cli.COMMANDS
    try:
        cli.main(["--help"])
    except SystemExit:
        pass
    assert "signup" in capsys.readouterr().out
