"""Self-registration with the admin's invite code (REGISTRATION_CODE): off by
default, only ever creates a 'user', and the new account then logs in normally.
Run with the server venv: python -m pytest tests/server"""

from __future__ import annotations

import dataclasses

import pytest
from test_server_api import PASSWORD, login

from monitor_server import config, db

CODE = "friends-2026"


@pytest.fixture
def invite(monkeypatch):
    monkeypatch.setattr(
        config,
        "settings",
        dataclasses.replace(config.settings, registration_code=CODE),
    )


def body(**overrides) -> dict:
    return {
        "username": "Newbie@Example.com",
        "password": PASSWORD,
        "invite_code": CODE,
        **overrides,
    }


def role_of(username: str) -> str | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT role FROM users WHERE username = ?", (username,)
        ).fetchone()
    return row[0] if row else None


def test_registration_is_off_by_default(client):
    assert config.settings.registration_code == ""
    r = client.post("/auth/register", json=body())
    assert r.status_code == 403 and "off" in r.json()["detail"]
    assert role_of("newbie@example.com") is None
    assert (
        client.get("/register", follow_redirects=False).headers["location"] == "/login"
    )
    assert "/register" not in client.get("/login").text


def test_register_with_the_invite_code_then_log_in(client, invite):
    r = client.post("/auth/register", json=body())
    assert r.status_code == 201
    assert r.json() == {
        "user_id": r.json()["user_id"],
        "username": "newbie@example.com",
        "role": "user",
    }
    headers = login(client, "newbie@example.com")
    me = client.get("/api/me", headers=headers).json()
    assert me["username"] == "newbie@example.com" and me["role"] == "user"


def test_wrong_or_missing_code_is_refused(client, invite):
    r = client.post("/auth/register", json=body(invite_code="guess"))
    assert r.status_code == 403 and "invite code" in r.json()["detail"]
    assert client.post("/auth/register", json=body(invite_code="")).status_code == 422
    assert role_of("newbie@example.com") is None


def test_registration_never_creates_an_admin(client, invite):
    r = client.post("/auth/register", json={**body(), "role": "admin"})
    assert r.status_code == 201  # the extra field is ignored
    assert role_of("newbie@example.com") == "user"


def test_taken_names_and_weak_passwords(client, invite):
    assert client.post("/auth/register", json=body(username="alice")).status_code == 409
    weak = client.post("/auth/register", json=body(password="short"))
    assert weak.status_code == 400
    bad = client.post("/auth/register", json=body(username="no spaces"))
    assert bad.status_code == 400


def test_dashboard_register_page(client, invite):
    assert "/register" in client.get("/login").text
    assert "Invite code" in client.get("/register").text
    mismatch = client.post(
        "/register",
        data={
            "username": "web@example.com",
            "password": PASSWORD,
            "repeat_password": "different-1",
            "invite_code": CODE,
        },
    )
    assert mismatch.status_code == 400 and role_of("web@example.com") is None
    wrong = client.post(
        "/register",
        data={
            "username": "web@example.com",
            "password": PASSWORD,
            "repeat_password": PASSWORD,
            "invite_code": "nope",
        },
    )
    assert wrong.status_code == 403
    r = client.post(
        "/register",
        data={
            "username": "web@example.com",
            "password": PASSWORD,
            "repeat_password": PASSWORD,
            "invite_code": CODE,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?registered=1")
    assert role_of("web@example.com") == "user"
    page = client.get(r.headers["location"]).text
    assert "Account created" in page and 'value="web@example.com"' in page
    assert "monitor_session" not in r.headers.get("set-cookie", "")  # no cookie write
