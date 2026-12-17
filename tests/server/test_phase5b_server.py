"""Phase 5B server tests: CSV export (role scoping, filters, formula safety) and
the per-day totals behind the activity chart.
Run with the server venv: python -m pytest tests/server"""

from __future__ import annotations

import csv
import io

from test_server_api import event, login, user_id, web_login


def upload(client, headers, *events) -> None:
    r = client.post("/events", json=list(events), headers=headers)
    assert r.status_code == 200, r.text


def read_csv(response) -> list[dict[str, str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    text = response.content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def seed(client) -> dict[str, dict[str, str]]:
    alice = login(client, "alice")
    bob = login(client, "bob")
    upload(client, alice, event("a1", app_name="Code.exe", title="alice secret plan"))
    upload(
        client,
        alice,
        event(
            "a2",
            source="browser",
            app_name="chrome",
            title="Docs",
            extra={"domain": "docs.python.org", "url": "https://docs.python.org/3/"},
        ),
    )
    upload(client, bob, event("b1", app_name="bob-only.exe", title="bob diary"))
    return {"alice": alice, "bob": bob, "admin": login(client, "admin")}


# ---------- role scoping (required test) ----------


def test_user_cannot_export_another_users_data(client):
    h = seed(client)
    bob_id = user_id("bob")
    for path in ("/api/export/events.csv", "/api/export/totals.csv"):
        r = client.get(path, params={"user_id": bob_id}, headers=h["alice"])
        assert r.status_code == 403, path
        assert "bob" not in r.text


def test_user_export_contains_only_their_own_rows(client):
    h = seed(client)
    rows = read_csv(client.get("/api/export/events.csv", headers=h["alice"]))
    assert {r["user"] for r in rows} == {"alice"}
    assert len(rows) == 2
    totals = read_csv(client.get("/api/export/totals.csv", headers=h["alice"]))
    assert {r["user"] for r in totals} == {"alice"}
    assert "bob-only.exe" not in {r["name"] for r in totals}


def test_dashboard_cookie_export_is_scoped_too(client):
    seed(client)
    web_login(client, "alice")  # the download link uses the session cookie
    rows = read_csv(client.get("/api/export/events.csv"))
    assert {r["user"] for r in rows} == {"alice"}
    r = client.get("/api/export/events.csv", params={"user_id": user_id("bob")})
    assert r.status_code == 403


def test_admin_exports_one_user_or_everyone(client):
    h = seed(client)
    one = read_csv(
        client.get(
            "/api/export/events.csv",
            params={"user_id": user_id("bob")},
            headers=h["admin"],
        )
    )
    assert {r["user"] for r in one} == {"bob"}
    everyone = read_csv(client.get("/api/export/events.csv", headers=h["admin"]))
    assert {r["user"] for r in everyone} == {"alice", "bob"}


def test_export_needs_login(client):
    client.cookies.clear()
    assert client.get("/api/export/events.csv").status_code == 401
    assert client.get("/api/export/totals.csv").status_code == 401


# ---------- content ----------


def test_events_csv_columns_and_filters(client):
    h = seed(client)
    rows = read_csv(
        client.get(
            "/api/export/events.csv", params={"source": "browser"}, headers=h["alice"]
        )
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "browser" and row["domain"] == "docs.python.org"
    assert row["url"] == "https://docs.python.org/3/"
    assert row["duration_sec"] == "12" and row["start_utc"].startswith("2026-12-17")
    # Date filter: nothing on another day.
    empty = read_csv(
        client.get(
            "/api/export/events.csv",
            params={"from": "2026-12-18T00:00:00Z", "to": "2026-12-19T00:00:00Z"},
            headers=h["alice"],
        )
    )
    assert empty == []


def test_totals_csv_has_app_and_site_sections(client):
    h = seed(client)
    rows = read_csv(client.get("/api/export/totals.csv", headers=h["alice"]))
    by_kind = {(r["kind"], r["name"]): r for r in rows}
    assert by_kind[("app", "Code.exe")]["total_sec"] == "12"
    assert by_kind[("app", "Code.exe")]["duration"] == "0:00:12"
    assert by_kind[("site", "docs.python.org")]["events"] == "1"


def test_csv_neutralises_formulas_in_agent_text(client):
    alice = login(client, "alice")
    upload(client, alice, event("evil", app_name="=cmd|' /C calc'!A0", title="+SUM(1)"))
    rows = read_csv(client.get("/api/export/events.csv", headers=alice))
    assert rows[0]["app"] == "'=cmd|' /C calc'!A0"
    assert rows[0]["title"] == "'+SUM(1)"


def test_export_filename_names_the_user_and_range(client):
    h = seed(client)
    r = client.get(
        "/api/export/events.csv",
        params={"from": "2026-12-17T00:00:00Z", "to": "2026-12-18T00:00:00Z"},
        headers=h["alice"],
    )
    disposition = r.headers["content-disposition"]
    assert 'filename="monitor-events-alice-2026-12-17_2026-12-18.csv"' in disposition
    r = client.get("/api/export/totals.csv", headers=h["admin"])
    assert "monitor-totals-all-users-all-time.csv" in r.headers["content-disposition"]


# ---------- per-day totals (activity chart) ----------


def test_daily_totals_follow_the_viewers_timezone(client):
    alice = login(client, "alice")
    # 20:00 UTC on Dec 17 = 01:30 on Dec 18 in UTC+5:30.
    upload(
        client,
        alice,
        event(
            "d1",
            start_ts="2026-12-17T09:00:00Z",
            end_ts="2026-12-17T09:10:00Z",
            duration_sec=600,
        ),
        event(
            "d2",
            start_ts="2026-12-17T20:00:00Z",
            end_ts="2026-12-17T20:05:00Z",
            duration_sec=300,
        ),
    )
    utc = client.get("/api/daily", headers=alice).json()
    assert utc == [{"day": "2026-12-17", "total_sec": 900, "events": 2}]
    ist = client.get("/api/daily", params={"tz_offset": 330}, headers=alice).json()
    assert ist == [
        {"day": "2026-12-17", "total_sec": 600, "events": 1},
        {"day": "2026-12-18", "total_sec": 300, "events": 1},
    ]


def test_daily_is_role_scoped(client):
    h = seed(client)
    r = client.get("/api/daily", params={"user_id": user_id("bob")}, headers=h["alice"])
    assert r.status_code == 403
    mine = client.get("/api/daily", headers=h["alice"]).json()
    assert sum(d["total_sec"] for d in mine) == 12  # alice's window event only
    everyone = client.get("/api/daily", headers=h["admin"]).json()
    assert sum(d["total_sec"] for d in everyone) == 24


def test_dashboard_has_charts_and_csv_links(client):
    web_login(client, "alice")
    page = client.get("/dashboard").text
    for marker in (
        'id="chart-daily"',
        'id="chart-apps"',
        'id="chart-sites"',
        'id="dl-events"',
        'id="dl-totals"',
    ):
        assert marker in page
    # Charts are drawn by our own script: the CSP still allows no other origin.
    csp = client.get("/dashboard").headers["content-security-policy"]
    assert "default-src 'self'" in csp and "http" not in csp
