"""Final phase, server side: admin seeded from server/.env, admin-only user
management (create, promote/demote) with the last-admin guard, change-my-
password revoking every token, and the dashboard Users / Password pages.
Run with the server venv: python -m pytest tests/server"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from test_server_api import PASSWORD, login, user_id, web_login

from monitor_server import db, manage
from monitor_server.auth import verify_password

NEW_PASSWORD = "brand-new-pass-9"


def role_of(username: str) -> str:
    with db.connect() as conn:
        return conn.execute(
            "SELECT role FROM users WHERE username = ?", (username,)
        ).fetchone()[0]


def page_csrf(client: TestClient, path: str) -> str:
    page = client.get(path)
    assert page.status_code == 200, page.text
    match = re.search(r'name="csrf" value="([^"]+)"', page.text)
    assert match, f"{path} should carry a CSRF token"
    return match.group(1)


# ---------- admin seed from server/.env ----------


def test_seed_admin_from_env_creates_it_once(client, monkeypatch, tmp_path):
    monkeypatch.setenv("SEED_ADMIN_USERNAME", "Admin@Gmail.com")
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "seeded-password-1")
    db.main([])
    with db.connect() as conn:
        row = conn.execute(
            "SELECT role, password_hash FROM users WHERE username = 'admin@gmail.com'"
        ).fetchone()
    assert row["role"] == "admin"
    assert row["password_hash"].startswith("$argon2")  # never stored in plain text
    assert verify_password(row["password_hash"], "seeded-password-1")

    # Re-running never resets a password that was changed since.
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "another-password-2")
    db.main([])
    with db.connect() as conn:
        again = conn.execute(
            "SELECT password_hash FROM users WHERE username = 'admin@gmail.com'"
        ).fetchone()[0]
    assert again == row["password_hash"]


def test_seed_needs_both_values(client, monkeypatch):
    from monitor_server import config

    monkeypatch.setenv("SEED_ADMIN_USERNAME", "admin@gmail.com")
    monkeypatch.delenv("SEED_ADMIN_PASSWORD", raising=False)
    assert config.seed_admin_credentials() is None
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "short")
    with pytest.raises(SystemExit):  # too weak: refused, nothing created
        db.main([])
    with db.connect() as conn:
        assert not conn.execute(
            "SELECT 1 FROM users WHERE username = 'admin@gmail.com'"
        ).fetchone()


def test_no_credentials_in_source():
    from pathlib import Path

    src = Path(manage.__file__).resolve().parent
    for path in src.rglob("*.py"):
        assert "admin@gmail.com" not in path.read_text(encoding="utf-8"), path


# ---------- user management API: admin only ----------


def test_user_cannot_create_users_or_change_roles(client):
    alice = login(client, "alice")
    r = client.post(
        "/api/users",
        json={"username": "mallory", "password": PASSWORD, "role": "admin"},
        headers=alice,
    )
    assert r.status_code == 403
    r = client.post(
        f"/api/users/{user_id('alice')}/role", json={"role": "admin"}, headers=alice
    )
    assert r.status_code == 403
    assert role_of("alice") == "user"


def test_admin_creates_users_and_promotes_demotes(client):
    admin = login(client, "admin")
    r = client.post(
        "/api/users",
        json={"username": "carol@example.com", "password": PASSWORD},
        headers=admin,
    )
    assert r.status_code == 201
    assert r.json()["role"] == "user"
    dup = client.post(
        "/api/users",
        json={"username": "carol@example.com", "password": PASSWORD},
        headers=admin,
    )
    assert dup.status_code == 409
    weak = client.post(
        "/api/users", json={"username": "dave", "password": "x"}, headers=admin
    )
    assert weak.status_code == 400

    carol = user_id("carol@example.com")
    r = client.post(f"/api/users/{carol}/role", json={"role": "admin"}, headers=admin)
    assert r.status_code == 200 and r.json()["role"] == "admin"
    r = client.post(f"/api/users/{carol}/role", json={"role": "user"}, headers=admin)
    assert r.status_code == 200 and role_of("carol@example.com") == "user"
    assert (
        client.post(
            "/api/users/9999/role", json={"role": "admin"}, headers=admin
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/users/{carol}/role", json={"role": "root"}, headers=admin
        ).status_code
        == 422
    )


def test_last_admin_cannot_be_demoted(client):
    admin = login(client, "admin")
    r = client.post(
        f"/api/users/{user_id('admin')}/role", json={"role": "user"}, headers=admin
    )
    assert r.status_code == 409
    assert role_of("admin") == "admin"
    # With a second admin, either one may step down, but not both.
    client.post(
        f"/api/users/{user_id('alice')}/role", json={"role": "admin"}, headers=admin
    )
    alice = login(client, "alice")
    r = client.post(
        f"/api/users/{user_id('admin')}/role", json={"role": "user"}, headers=alice
    )
    assert r.status_code == 200
    r = client.post(
        f"/api/users/{user_id('alice')}/role", json={"role": "user"}, headers=alice
    )
    assert r.status_code == 409 and role_of("alice") == "admin"


def test_cli_set_role_guards_the_last_admin(client, capsys):
    manage.main(["set-role", "alice", "admin"])
    assert role_of("alice") == "admin"
    manage.main(["set-role", "alice", "user"])
    assert role_of("alice") == "user"
    with pytest.raises(SystemExit):
        manage.main(["set-role", "admin", "user"])
    assert role_of("admin") == "admin"
    with db.connect() as conn, pytest.raises(manage.LastAdminError):
        manage.set_role(conn, "admin", "user")


# ---------- change my password ----------


def test_change_password_revokes_every_token(client):
    alice_pc = login(client, "alice", device="pc")
    alice_laptop = login(client, "alice", device="laptop")
    bob = login(client, "bob")
    r = client.post(
        "/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=alice_pc,
    )
    assert r.status_code == 204
    for headers in (alice_pc, alice_laptop):
        assert client.get("/api/me", headers=headers).status_code == 401
    assert client.get("/api/me", headers=bob).status_code == 200  # others untouched
    old = client.post(
        "/auth/login",
        json={"username": "alice", "password": PASSWORD, "device_name": "pc"},
    )
    assert old.status_code == 401
    new = client.post(
        "/auth/login",
        json={"username": "alice", "password": NEW_PASSWORD, "device_name": "pc"},
    )
    assert new.status_code == 200


def test_change_password_needs_the_current_one(client):
    alice = login(client, "alice")
    for body in (
        {"current_password": "wrong-password", "new_password": NEW_PASSWORD},
        {"current_password": PASSWORD, "new_password": "short"},
        {"current_password": PASSWORD, "new_password": PASSWORD},
    ):
        assert (
            client.post("/auth/password", json=body, headers=alice).status_code == 400
        )
    assert client.get("/api/me", headers=alice).status_code == 200
    assert (
        client.post(
            "/auth/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        ).status_code
        == 401
    )  # needs a Bearer token


def test_dashboard_password_form(client):
    agent = login(client, "alice")
    web_login(client, "alice")
    csrf = page_csrf(client, "/account/password")
    forged = client.post(
        "/account/password",
        data={
            "csrf": "forged",
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "repeat_password": NEW_PASSWORD,
        },
        follow_redirects=False,
    )
    assert forged.status_code == 403
    mismatch = client.post(
        "/account/password",
        data={
            "csrf": csrf,
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "repeat_password": "different-pass",
        },
        follow_redirects=False,
    )
    assert mismatch.status_code == 400
    r = client.post(
        "/account/password",
        data={
            "csrf": csrf,
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "repeat_password": NEW_PASSWORD,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/login?changed=1"
    assert (
        client.get("/api/me", headers=agent).status_code == 401
    )  # agent token revoked
    assert "Password changed" in client.get("/login?changed=1").text


# ---------- dashboard Users page ----------


def test_users_page_is_admin_only(client):
    web_login(client, "alice")
    r = client.get("/dashboard/users", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    r = client.post(
        "/dashboard/users",
        data={"csrf": "x", "username": "mallory", "password": PASSWORD},
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert "Users</a>" not in client.get("/dashboard").text  # no nav link for users
    client.cookies.clear()
    r = client.get("/dashboard/users", follow_redirects=False)
    assert r.headers["location"] == "/login"


def test_users_page_creates_and_changes_roles(client):
    web_login(client, "admin")
    page = client.get("/dashboard/users").text
    for name in ("admin", "alice", "bob"):
        assert name in page
    assert "Users</a>" in client.get("/dashboard").text
    csrf = page_csrf(client, "/dashboard/users")
    r = client.post(
        "/dashboard/users",
        data={
            "csrf": csrf,
            "username": "erin@example.com",
            "password": PASSWORD,
            "role": "user",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and role_of("erin@example.com") == "user"
    r = client.post(
        f"/dashboard/users/{user_id('erin@example.com')}/role",
        data={"csrf": csrf, "role": "admin"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and role_of("erin@example.com") == "admin"
    forged = client.post(
        f"/dashboard/users/{user_id('bob')}/role",
        data={"csrf": "forged", "role": "admin"},
        follow_redirects=False,
    )
    assert forged.status_code == 403 and role_of("bob") == "user"


def test_users_page_refuses_demoting_the_last_admin(client):
    web_login(client, "admin")
    csrf = page_csrf(client, "/dashboard/users")
    r = client.post(
        f"/dashboard/users/{user_id('admin')}/role",
        data={"csrf": csrf, "role": "user"},
        follow_redirects=False,
    )
    assert r.status_code == 409 and "last admin" in r.text.lower()
    assert role_of("admin") == "admin"


def test_admin_dashboard_shows_terminal_card(client):
    web_login(client, "admin")
    assert 'id="terminal-table"' in client.get("/dashboard").text
