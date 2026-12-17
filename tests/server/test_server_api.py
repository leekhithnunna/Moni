"""Phase 2A server tests: auth, strict role scoping, idempotent upsert ingest.
Run with the server venv: python -m pytest tests/server"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitor_server import config, db, manage
from monitor_server.api import routes_auth
from monitor_server.web.app import create_app

PASSWORD = "correct-horse-1"
T0 = "2026-12-17T09:00:00+00:00"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_settings = dataclasses.replace(
        config.settings,
        db_path=tmp_path / "monitor.db",
        jwt_secret="test-secret-0123456789-0123456789-0123456789",
    )
    monkeypatch.setattr(config, "settings", test_settings)
    db.init_db()
    with db.connect() as conn:
        manage.create_user(conn, "admin", PASSWORD, role="admin")
        manage.create_user(conn, "alice", PASSWORD)
        manage.create_user(conn, "bob", PASSWORD)
    with TestClient(create_app()) as c:
        yield c


def login(client: TestClient, username: str, device: str = "pc") -> dict[str, str]:
    r = client.post(
        "/auth/login",
        json={"username": username, "password": PASSWORD, "device_name": device},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def user_id(username: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT id FROM users WHERE username = ?", (username,)
        ).fetchone()[0]


def event(cid: str, **overrides) -> dict:
    return {
        "client_event_id": cid,
        "source": "window",
        "app_name": "Code.exe",
        "title": "x",
        "start_ts": T0,
        "end_ts": "2026-12-17T09:00:12+00:00",
        "duration_sec": 12,
        **overrides,
    }


def rows(cid: str) -> list[sqlite3.Row]:
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM activity_events WHERE client_event_id = ?", (cid,)
        ).fetchall()


# ---------- auth ----------


def test_login_returns_token_and_role(client):
    r = client.post(
        "/auth/login",
        json={"username": "Admin", "password": PASSWORD, "device_name": "pc"},
    )
    assert r.status_code == 200
    assert r.json()["role"] == "admin" and r.json()["token"]


@pytest.mark.parametrize(
    "username,password", [("alice", "wrong-pass"), ("nobody", PASSWORD)]
)
def test_bad_login_is_401_with_same_message(client, username, password):
    r = client.post(
        "/auth/login",
        json={"username": username, "password": password, "device_name": "pc"},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid username or password"


def test_requests_without_valid_token_are_401(client):
    assert client.get("/api/events").status_code == 401
    bad = {"Authorization": "Bearer not.a.jwt"}
    assert client.get("/api/events", headers=bad).status_code == 401


def test_logout_revokes_token(client):
    h = login(client, "alice")
    assert client.get("/api/me", headers=h).status_code == 200
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/api/me", headers=h).status_code == 401
    assert client.post("/events", json=[event("e1")], headers=h).status_code == 401


def test_new_login_on_same_device_revokes_old_token(client):
    old = login(client, "alice", "laptop")
    new = login(client, "alice", "laptop")
    assert client.get("/api/me", headers=old).status_code == 401
    assert client.get("/api/me", headers=new).status_code == 200


def test_login_upserts_device_and_opens_session(client):
    login(client, "alice", "laptop")
    login(client, "alice", "laptop")
    with db.connect() as conn:
        devices = conn.execute(
            "SELECT * FROM devices WHERE device_name='laptop'"
        ).fetchall()
        sessions = conn.execute("SELECT * FROM auth_sessions ORDER BY id").fetchall()
    assert len(devices) == 1
    assert [s["logout_at"] is None for s in sessions] == [False, True]


# ---------- role scoping ----------


def test_user_token_is_refused_another_users_events(client):
    bob = login(client, "bob")
    client.post("/events", json=[event("bob-1")], headers=bob)

    alice = login(client, "alice")
    r = client.get("/api/events", params={"user_id": user_id("bob")}, headers=alice)
    assert r.status_code == 403


def test_user_sees_only_own_events(client):
    client.post("/events", json=[event("a1")], headers=login(client, "alice"))
    client.post("/events", json=[event("b1")], headers=login(client, "bob"))
    r = client.get("/api/events", headers=login(client, "alice", "other-pc"))
    assert r.status_code == 200
    assert [e["username"] for e in r.json()] == ["alice"]
    # Asking for yourself explicitly is fine.
    r = client.get(
        "/api/events",
        params={"user_id": user_id("alice")},
        headers=login(client, "alice"),
    )
    assert r.status_code == 200 and len(r.json()) == 1


def test_users_list_is_admin_only(client):
    assert client.get("/api/users", headers=login(client, "alice")).status_code == 403
    r = client.get("/api/users", headers=login(client, "admin"))
    assert r.status_code == 200
    assert {u["username"] for u in r.json()} == {"admin", "alice", "bob"}


def test_admin_reads_one_user_or_everyone(client):
    client.post("/events", json=[event("a1")], headers=login(client, "alice"))
    client.post("/events", json=[event("b1")], headers=login(client, "bob"))
    admin = login(client, "admin")
    everyone = client.get("/api/events", headers=admin).json()
    assert {e["username"] for e in everyone} == {"alice", "bob"}
    only_bob = client.get(
        "/api/events", params={"user_id": user_id("bob")}, headers=admin
    )
    assert [e["username"] for e in only_bob.json()] == ["bob"]


def test_role_change_applies_to_existing_token(client):
    h = login(client, "alice")
    assert client.get("/api/users", headers=h).status_code == 403
    with db.connect() as conn:
        manage.set_role(conn, "alice", "admin")
    assert client.get("/api/users", headers=h).status_code == 200


# ---------- ingest ----------


def test_updated_event_upserts_without_duplicate(client):
    h = login(client, "alice")
    opened = event(
        "proc-1", source="process", title=None, end_ts=None, duration_sec=None
    )
    assert client.post("/events", json=[opened], headers=h).json() == {"accepted": 1}

    closed = {**opened, "end_ts": "2026-12-17T09:05:00+00:00", "duration_sec": 300}
    assert client.post("/events", json=[closed], headers=h).status_code == 200

    [row] = rows("proc-1")
    assert row["end_ts"] == "2026-12-17T09:05:00+00:00" and row["duration_sec"] == 300


def test_late_stale_copy_never_overwrites_newer_close(client):
    h = login(client, "alice")
    opened = event("proc-2", source="process", end_ts=None, duration_sec=None)
    closed = {**opened, "end_ts": "2026-12-17T09:05:00+00:00", "duration_sec": 300}
    client.post("/events", json=[closed], headers=h)
    client.post("/events", json=[opened], headers=h)  # stale open copy arrives late
    [row] = rows("proc-2")
    assert row["end_ts"] == "2026-12-17T09:05:00+00:00" and row["duration_sec"] == 300


def test_owner_comes_from_token_not_body(client):
    h = login(client, "alice")
    client.post("/events", json=[event("spoof", user_id=user_id("bob"))], headers=h)
    [row] = rows("spoof")
    assert row["user_id"] == user_id("alice")


def test_same_client_id_from_two_users_are_separate_rows(client):
    client.post("/events", json=[event("same")], headers=login(client, "alice"))
    client.post("/events", json=[event("same")], headers=login(client, "bob"))
    assert len(rows("same")) == 2


def test_all_five_sources_accepted_and_others_rejected(client):
    h = login(client, "alice")
    good = [event(f"s-{s}", source=s) for s in config.EVENT_SOURCES]
    assert client.post("/events", json=good, headers=h).json() == {"accepted": 5}
    assert (
        client.post(
            "/events", json=[event("bad", source="keys")], headers=h
        ).status_code
        == 422
    )


def test_timestamps_normalized_to_utc_and_filterable(client):
    h = login(client, "alice")
    client.post(
        "/events",
        json=[
            event(
                "tz",
                start_ts="2026-12-17T14:30:00+05:30",
                end_ts=None,
                duration_sec=None,
            )
        ],
        headers=h,
    )
    assert rows("tz")[0]["start_ts"] == "2026-12-17T09:00:00+00:00"
    inside = client.get(
        "/api/events",
        params={"from": "2026-12-17T08:59:00Z", "to": "2026-12-17T09:01:00Z"},
        headers=h,
    )
    outside = client.get(
        "/api/events", params={"from": "2026-12-17T09:01:00Z"}, headers=h
    )
    assert len(inside.json()) == 1 and outside.json() == []


def test_batch_size_is_limited(client):
    h = login(client, "alice")
    too_many = [event(f"e{i}") for i in range(config.settings.ingest_max_batch + 1)]
    assert client.post("/events", json=too_many, headers=h).status_code == 422


def test_sqlite_util_copies_are_identical():
    root = Path(__file__).resolve().parents[2]
    agent = root / "agent/src/monitor_agent/sqlite_util.py"
    server = root / "server/src/monitor_server/sqlite_util.py"
    assert agent.read_bytes() == server.read_bytes()


# ---------- Phase 2B: dashboard, cookie sessions, totals ----------


def web_login(client: TestClient, username: str) -> TestClient:
    client.cookies.clear()
    r = client.post(
        "/login",
        data={"username": username, "password": PASSWORD},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    return client


def test_dashboard_requires_login(client):
    r = client.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/login").status_code == 200


def test_bad_web_login_shows_error(client):
    r = client.post("/login", data={"username": "alice", "password": "nope-nope"})
    assert r.status_code == 401 and "Invalid username or password" in r.text
    assert "monitor_session" not in client.cookies


def test_cookie_is_signed_httponly_strict(client):
    r = client.post(
        "/login",
        data={"username": "alice", "password": PASSWORD},
        follow_redirects=False,
    )
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    client.cookies.set("monitor_session", client.cookies["monitor_session"] + "x")
    assert client.get("/api/me").status_code == 401  # tampered signature


def test_user_dashboard_cookie_reads_only_own_data(client):
    client.post("/events", json=[event("a1")], headers=login(client, "alice"))
    client.post("/events", json=[event("b1")], headers=login(client, "bob"))
    web_login(client, "alice")
    page = client.get("/dashboard")
    assert page.status_code == 200 and 'data-role="user"' in page.text
    assert 'id="f-user"' not in page.text  # no user picker for users
    assert [e["username"] for e in client.get("/api/events").json()] == ["alice"]
    assert (
        client.get("/api/events", params={"user_id": user_id("bob")}).status_code == 403
    )
    assert (
        client.get("/api/totals", params={"user_id": user_id("bob")}).status_code == 403
    )
    assert client.get("/api/users").status_code == 403


def test_admin_dashboard_has_picker_and_sees_everyone(client):
    client.post("/events", json=[event("a1")], headers=login(client, "alice"))
    client.post(
        "/events", json=[event("b1", duration_sec=30)], headers=login(client, "bob")
    )
    web_login(client, "admin")
    page = client.get("/dashboard")
    assert 'data-role="admin"' in page.text and 'id="f-user"' in page.text
    by_user = client.get("/api/totals", params={"group_by": "user"}).json()
    assert {(t["username"], t["total_sec"]) for t in by_user} == {
        ("alice", 12),
        ("bob", 30),
    }


def test_cookie_cannot_write(client):
    """The cookie authenticates reads only, so cross-site posts can't use it."""
    web_login(client, "alice")
    assert client.post("/events", json=[event("csrf")]).status_code == 401
    assert client.post("/auth/logout").status_code == 401


def test_dashboard_session_cannot_upload_events(client):
    opened = routes_auth.open_session("alice", PASSWORD, device_name=None)
    h = {"Authorization": f"Bearer {opened.token}"}
    assert client.post("/events", json=[event("x")], headers=h).status_code == 403
    assert client.get("/api/me", headers=h).json()["device_id"] is None


def test_web_logout_ends_session(client):
    web_login(client, "alice")
    cookie = client.cookies["monitor_session"]
    r = client.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    client.cookies.set("monitor_session", cookie)  # replaying the old cookie fails
    assert client.get("/api/me").status_code == 401


def test_totals_by_app_and_date_range(client):
    h = login(client, "alice")
    client.post(
        "/events",
        json=[
            event("w1", app_name="Code.exe", duration_sec=100),
            event("w2", app_name="Code.exe", duration_sec=50),
            event("w3", app_name="chrome.exe", duration_sec=70),
            event(
                "old",
                app_name="chrome.exe",
                start_ts="2026-12-01T09:00:00+00:00",
                end_ts="2026-12-01T10:00:00+00:00",
                duration_sec=3600,
            ),
            event("i1", source="idle", app_name=None, duration_sec=40),
        ],
        headers=h,
    )
    r = client.get(
        "/api/totals", params={"from": "2026-12-17T00:00:00Z"}, headers=h
    ).json()
    assert [(t["app_name"], t["total_sec"], t["events"]) for t in r] == [
        ("Code.exe", 150, 2),
        ("chrome.exe", 70, 1),
    ]
    idle = client.get(
        "/api/totals", params={"source": "idle", "group_by": "user"}, headers=h
    )
    assert idle.json()[0]["total_sec"] == 40


def test_visible_only_hides_background_processes(client):
    h = login(client, "alice")
    proc = {"source": "process", "title": None}
    client.post(
        "/events",
        json=[
            event("win", app_name="Code.exe"),
            event("p1", app_name="Code.exe", **proc),
            event("p2", app_name="HPHelper.exe", **proc),
        ],
        headers=h,
    )
    every = client.get("/api/events", params={"source": "process"}, headers=h).json()
    visible = client.get(
        "/api/events", params={"source": "process", "visible_only": "true"}, headers=h
    ).json()
    assert {e["app_name"] for e in every} == {"Code.exe", "HPHelper.exe"}
    assert [e["app_name"] for e in visible] == ["Code.exe"]
    # Other sources are untouched by the toggle.
    win = client.get(
        "/api/events", params={"source": "window", "visible_only": "true"}, headers=h
    )
    assert len(win.json()) == 1


def test_visible_only_does_not_leak_other_users_windows(client):
    """Bob focusing Code.exe must not make Alice's Code.exe process 'visible'."""
    client.post(
        "/events", json=[event("bw", app_name="Code.exe")], headers=login(client, "bob")
    )
    h = login(client, "alice")
    client.post(
        "/events", json=[event("ap", app_name="Code.exe", source="process")], headers=h
    )
    r = client.get("/api/events", params={"visible_only": "true"}, headers=h)
    assert r.json() == []


def test_security_headers_present(client):
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_visible_flag_is_sticky_and_filters(client):
    h = login(client, "alice")
    base = event(
        "p-vis",
        source="process",
        app_name="Notion.exe",
        title=None,
        end_ts=None,
        duration_sec=None,
    )
    client.post(
        "/events", json=[{**base, "extra": {"has_visible_window": False}}], headers=h
    )
    q = {"source": "process", "visible_only": "true"}
    assert client.get("/api/events", params=q, headers=h).json() == []

    client.post(
        "/events", json=[{**base, "extra": {"has_visible_window": True}}], headers=h
    )
    # A stale copy without the flag arrives late: the flag must survive.
    client.post(
        "/events", json=[{**base, "extra": {"has_visible_window": False}}], headers=h
    )
    [row] = client.get("/api/events", params=q, headers=h).json()
    assert row["extra"]["has_visible_window"] is True
    assert len(rows("p-vis")) == 1


def test_browser_events_ingest_and_total_by_domain(client):
    h = login(client, "alice")
    browser = {"source": "browser", "app_name": "chrome"}
    client.post(
        "/events",
        json=[
            event(
                "b1",
                title="Moni",
                extra={"domain": "github.com", "url": "https://github.com/x"},
                duration_sec=40,
                **browser,
            ),
            event(
                "b2",
                title="PR",
                extra={"domain": "github.com", "url": "https://github.com/y"},
                duration_sec=20,
                **browser,
            ),
            event(
                "b3",
                title="Docs",
                extra={"domain": "python.org", "url": "https://python.org"},
                duration_sec=15,
                **browser,
            ),
        ],
        headers=h,
    )
    r = client.get(
        "/api/totals", params={"source": "browser", "group_by": "domain"}, headers=h
    )
    assert [(t["domain"], t["total_sec"], t["events"]) for t in r.json()] == [
        ("github.com", 60, 2),
        ("python.org", 15, 1),
    ]
    other = client.get(
        "/api/totals",
        params={"group_by": "domain", "user_id": user_id("bob")},
        headers=h,
    )
    assert other.status_code == 403
