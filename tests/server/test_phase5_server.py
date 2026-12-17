"""Phase 5A server tests: the TLS config switch and admin force-logout (revoke).
Run with the server venv: python -m pytest tests/server"""

from __future__ import annotations

import dataclasses
import re
import socket
import ssl
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server_api import event, login, user_id, web_login

from monitor_server import config, db, manage
from monitor_server.web import app as web_app

SERVER_ROOT = Path(__file__).resolve().parents[2] / "server"
sys.path.insert(0, str(SERVER_ROOT / "scripts"))
import make_dev_cert


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return make_dev_cert.generate(
        tmp_path_factory.mktemp("tls"), ["localhost", "127.0.0.1"]
    )


def with_tls(cert: Path | None, key: Path | None) -> config.Settings:
    return dataclasses.replace(config.settings, ssl_certfile=cert, ssl_keyfile=key)


# ---------- TLS config switch ----------


def test_plain_http_when_no_cert_configured():
    assert config.tls_options(with_tls(None, None)) == {}


def test_https_when_both_files_set(certs):
    opts = config.tls_options(with_tls(certs["cert"], certs["key"]))
    assert opts == {
        "ssl_certfile": str(certs["cert"]),
        "ssl_keyfile": str(certs["key"]),
    }


def test_half_configured_tls_is_an_error_not_silent_http(certs):
    with pytest.raises(config.TLSConfigError, match="both"):
        config.tls_options(with_tls(certs["cert"], None))
    with pytest.raises(config.TLSConfigError, match="both"):
        config.tls_options(with_tls(None, certs["key"]))


def test_missing_cert_file_is_an_error(certs, tmp_path):
    with pytest.raises(config.TLSConfigError, match="SSL_CERTFILE not found"):
        config.tls_options(with_tls(tmp_path / "nope.pem", certs["key"]))


def test_ssl_paths_come_from_env_relative_to_server(monkeypatch):
    monkeypatch.setenv("SSL_CERTFILE", "data/tls/server.pem")
    monkeypatch.setenv("SSL_KEYFILE", "  ")  # blank = unset
    s = config.load_settings()
    assert s.ssl_certfile == (SERVER_ROOT / "data/tls/server.pem").resolve()
    assert s.ssl_keyfile is None


def test_main_passes_tls_to_uvicorn(monkeypatch, certs):
    import uvicorn

    seen: dict = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(config, "settings", with_tls(certs["cert"], certs["key"]))
    web_app.main()
    assert seen["ssl_certfile"] == str(certs["cert"])
    assert seen["ssl_keyfile"] == str(certs["key"])
    assert seen["forwarded_allow_ips"] == "127.0.0.1"

    seen.clear()
    monkeypatch.setattr(config, "settings", with_tls(None, None))
    web_app.main()
    assert "ssl_certfile" not in seen  # plain HTTP


def test_main_refuses_to_start_with_broken_tls(monkeypatch, certs):
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("started"))
    monkeypatch.setattr(config, "settings", with_tls(certs["cert"], None))
    with pytest.raises(SystemExit, match="TLS config error"):
        web_app.main()


def test_dev_cert_handshake_verifies_against_its_ca(certs):
    """The generated server cert is accepted by a client trusting only ca.pem."""
    server_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_ctx.load_cert_chain(certs["cert"], certs["key"])
    client_ctx = ssl.create_default_context(cafile=str(certs["ca"]))

    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve() -> None:
        conn, _ = listener.accept()
        with server_ctx.wrap_socket(conn, server_side=True) as tls:
            tls.sendall(b"ok")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    with (
        socket.create_connection(("127.0.0.1", port)) as raw,
        client_ctx.wrap_socket(raw, server_hostname="localhost") as tls,
    ):
        assert tls.recv(2) == b"ok"
    thread.join(5)
    listener.close()

    # ...and a client using only the system CAs refuses it.
    strict = ssl.create_default_context()
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    thread = threading.Thread(target=lambda: _accept_quietly(listener, server_ctx))
    thread.start()
    with (
        socket.create_connection(("127.0.0.1", port)) as raw,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        strict.wrap_socket(raw, server_hostname="localhost")
    thread.join(5)
    listener.close()


def _accept_quietly(listener: socket.socket, ctx: ssl.SSLContext) -> None:
    conn, _ = listener.accept()
    try:
        ctx.wrap_socket(conn, server_side=True).close()
    except (ssl.SSLError, OSError):
        conn.close()


def test_hsts_only_over_https(client):
    assert "strict-transport-security" not in client.get("/health").headers
    with TestClient(client.app, base_url="https://testserver") as https:
        assert "max-age" in https.get("/health").headers["strict-transport-security"]


# ---------- admin force-logout: API ----------


def test_admin_revoke_ends_all_of_a_users_logins(client):
    admin = login(client, "admin")
    alice_pc = login(client, "alice", device="pc")
    alice_laptop = login(client, "alice", device="laptop")
    bob = login(client, "bob")

    r = client.post(f"/api/users/{user_id('alice')}/revoke", headers=admin)
    assert r.status_code == 200
    assert r.json() == {
        "user_id": user_id("alice"),
        "username": "alice",
        "sessions_ended": 2,
    }
    for headers in (alice_pc, alice_laptop):
        assert client.get("/api/me", headers=headers).status_code == 401
        assert (
            client.post("/events", json=[event("x")], headers=headers).status_code
            == 401
        )
    # Nobody else is affected.
    assert client.get("/api/me", headers=bob).status_code == 200
    assert client.get("/api/me", headers=admin).status_code == 200
    # Alice can log in again afterwards.
    assert client.get("/api/me", headers=login(client, "alice")).status_code == 200


def test_user_cannot_revoke_anyone(client):
    alice = login(client, "alice")
    bob = login(client, "bob")
    r = client.post(f"/api/users/{user_id('bob')}/revoke", headers=alice)
    assert r.status_code == 403
    assert client.get("/api/me", headers=bob).status_code == 200


def test_revoke_unknown_user_is_404(client):
    admin = login(client, "admin")
    assert client.post("/api/users/9999/revoke", headers=admin).status_code == 404


def test_revoke_api_needs_a_bearer_token_not_the_cookie(client):
    web_login(client, "admin")
    r = client.post(f"/api/users/{user_id('alice')}/revoke")
    assert r.status_code == 401


def test_users_list_shows_active_logins(client):
    admin = login(client, "admin")
    login(client, "alice", device="pc")
    login(client, "alice", device="laptop")
    users = {u["username"]: u for u in client.get("/api/users", headers=admin).json()}
    assert users["alice"]["active_sessions"] == 2
    assert users["bob"]["active_sessions"] == 0
    client.post(f"/api/users/{user_id('alice')}/revoke", headers=admin)
    users = {u["username"]: u for u in client.get("/api/users", headers=admin).json()}
    assert users["alice"]["active_sessions"] == 0


def test_manage_force_logout(client):
    alice = login(client, "alice")
    manage.main(["force-logout", "alice"])
    assert client.get("/api/me", headers=alice).status_code == 401
    with db.connect() as conn, pytest.raises(manage.UserError):
        manage.force_logout(conn, "nobody")


# ---------- admin force-logout: dashboard ----------


def dashboard_csrf(client: TestClient) -> str:
    page = client.get("/dashboard").text
    match = re.search(r'data-csrf="([^"]+)"', page)
    assert match, "admin dashboard should carry a CSRF token"
    return match.group(1)


def test_dashboard_force_logout(client):
    alice = login(client, "alice")
    web_login(client, "admin")
    r = client.post(
        "/dashboard/force-logout",
        data={"user_id": user_id("alice"), "csrf": dashboard_csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard?revoked=alice&ended=1"
    assert client.get("/api/me", headers=alice).status_code == 401
    assert client.get("/dashboard").status_code == 200  # admin still signed in


def test_dashboard_force_logout_needs_valid_csrf(client):
    alice = login(client, "alice")
    web_login(client, "admin")
    for csrf in ("", "forged"):
        r = client.post(
            "/dashboard/force-logout",
            data={"user_id": user_id("alice"), "csrf": csrf},
            follow_redirects=False,
        )
        assert r.status_code == 403
    assert client.get("/api/me", headers=alice).status_code == 200


def test_dashboard_csrf_is_bound_to_its_session(client):
    alice = login(client, "alice")
    web_login(client, "admin")
    old_csrf = dashboard_csrf(client)
    web_login(client, "admin")  # a new dashboard session
    r = client.post(
        "/dashboard/force-logout",
        data={"user_id": user_id("alice"), "csrf": old_csrf},
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert client.get("/api/me", headers=alice).status_code == 200


def test_user_dashboard_has_no_force_logout(client):
    bob = login(client, "bob")
    web_login(client, "alice")
    page = client.get("/dashboard").text
    assert "data-csrf" not in page and "accounts-card" not in page
    # Even a CSRF token minted for alice's own session doesn't make her an admin.
    from monitor_server import auth

    me = client.get("/api/me").json()
    r = client.post(
        "/dashboard/force-logout",
        data={"user_id": user_id("bob"), "csrf": auth.csrf_token(me["session_id"])},
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert client.get("/api/me", headers=bob).status_code == 200


def test_admin_force_logging_out_self_returns_to_login(client):
    web_login(client, "admin")
    r = client.post(
        "/dashboard/force-logout",
        data={"user_id": user_id("admin"), "csrf": dashboard_csrf(client)},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/login"
    assert client.get("/dashboard", follow_redirects=False).status_code == 303
