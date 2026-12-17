"""User management CLI (run by whoever operates the server).

    python -m monitor_server.manage add-user alice              # prompts for password
    python -m monitor_server.manage add-user carol --admin
    python -m monitor_server.manage list-users
    python -m monitor_server.manage set-password alice
    python -m monitor_server.manage set-role alice admin
    python -m monitor_server.manage force-logout alice          # revoke every login

Add --password-stdin to read the password from stdin instead of prompting.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta

from monitor_server import auth, config, db

log = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")


class UserError(ValueError):
    pass


def normalize_username(username: str) -> str:
    return username.strip().lower()


def validate_username(username: str) -> str:
    name = normalize_username(username)
    if not _USERNAME_RE.match(name):
        raise UserError("Username: 1-64 chars of a-z, 0-9, '.', '_' or '-'.")
    return name


def validate_password(password: str) -> str:
    if len(password) < config.settings.password_min_length:
        raise UserError(
            f"Password must be at least {config.settings.password_min_length} characters."
        )
    return password


def prompt_username(default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"Username{suffix}: ").strip()
    return value or (default or "")


def read_new_password(from_stdin: bool) -> str:
    if from_stdin:
        return validate_password(sys.stdin.readline().rstrip("\r\n"))
    while True:
        first = getpass.getpass("Password: ")
        if getpass.getpass("Repeat password: ") != first:
            print("Passwords do not match; try again.")
            continue
        try:
            return validate_password(first)
        except UserError as exc:
            print(exc)


def admin_exists(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        is not None
    )


def create_user(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    role: str = "user",
    display_name: str | None = None,
) -> int:
    name = validate_username(username)
    validate_password(password)
    if role not in config.ROLES:
        raise UserError(f"Role must be one of {config.ROLES}.")
    try:
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, role, display_name, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, auth.hash_password(password), role, display_name, db.now_iso()),
        )
    except sqlite3.IntegrityError:
        raise UserError(f"User '{name}' already exists.") from None
    return int(cur.lastrowid)


def _require_user(conn: sqlite3.Connection, username: str) -> int:
    row = conn.execute(
        "SELECT id FROM users WHERE username = ?", (normalize_username(username),)
    ).fetchone()
    if row is None:
        raise UserError(f"No user '{normalize_username(username)}'.")
    return int(row["id"])


def set_password(conn: sqlite3.Connection, username: str, password: str) -> None:
    user_id = _require_user(conn, username)
    validate_password(password)
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (auth.hash_password(password), user_id),
    )
    # A password change ends every session, revoking existing tokens.
    revoke_sessions(conn, user_id)


def revoke_sessions(conn: sqlite3.Connection, user_id: int) -> int:
    """End every open session of a user. Their tokens (agents and dashboard) stop
    working on the next request. Returns how many sessions were ended."""
    cur = conn.execute(
        "UPDATE auth_sessions SET logout_at = ? WHERE user_id = ? AND logout_at IS NULL",
        (db.now_iso(), user_id),
    )
    return cur.rowcount


def force_logout(conn: sqlite3.Connection, username: str) -> int:
    return revoke_sessions(conn, _require_user(conn, username))


def set_role(conn: sqlite3.Connection, username: str, role: str) -> None:
    if role not in config.ROLES:
        raise UserError(f"Role must be one of {config.ROLES}.")
    user_id = _require_user(conn, username)
    conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))


def _live_since() -> str:
    """Sessions that opened before this can only hold expired tokens."""
    hours = config.settings.jwt_expiry_hours
    return (
        (datetime.now(UTC) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
    )


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT u.id, u.username, u.role, u.display_name, u.created_at, "
        "(SELECT MAX(last_seen) FROM devices d WHERE d.user_id = u.id) AS last_seen, "
        "(SELECT COUNT(*) FROM auth_sessions s WHERE s.user_id = u.id "
        " AND s.logout_at IS NULL AND s.login_at >= ?) AS active_sessions "
        "FROM users u ORDER BY u.username",
        (_live_since(),),
    ).fetchall()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m monitor_server.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add-user", help="create an account")
    add.add_argument("username")
    add.add_argument("--admin", action="store_true", help="give the admin role")
    add.add_argument("--display-name")
    add.add_argument("--password-stdin", action="store_true")

    sub.add_parser("list-users", help="list accounts")

    pw = sub.add_parser(
        "set-password", help="change a password (ends that user's sessions)"
    )
    pw.add_argument("username")
    pw.add_argument("--password-stdin", action="store_true")

    role = sub.add_parser("set-role", help="change a role")
    role.add_argument("username")
    role.add_argument("role", choices=config.ROLES)

    out = sub.add_parser(
        "force-logout", help="revoke all of a user's logins (agents + dashboard)"
    )
    out.add_argument("username")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    db.init_db()

    try:
        if args.cmd == "add-user":
            password = read_new_password(args.password_stdin)
            with db.connect() as conn:
                create_user(
                    conn,
                    args.username,
                    password,
                    "admin" if args.admin else "user",
                    args.display_name,
                )
            log.info(
                "Created %s '%s'.",
                "admin" if args.admin else "user",
                normalize_username(args.username),
            )
        elif args.cmd == "list-users":
            with db.connect() as conn:
                rows = list_users(conn)
            print(
                f"{'ID':>4}  {'USERNAME':<20} {'ROLE':<6} {'LOGINS':>6}  "
                f"{'LAST SEEN':<26} CREATED"
            )
            for r in rows:
                print(
                    f"{r['id']:>4}  {r['username']:<20} {r['role']:<6} "
                    f"{r['active_sessions']:>6}  {r['last_seen'] or '-':<26} "
                    f"{r['created_at']}"
                )
        elif args.cmd == "set-password":
            password = read_new_password(args.password_stdin)
            with db.connect() as conn:
                set_password(conn, args.username, password)
            log.info("Password changed; that user's sessions were ended.")
        elif args.cmd == "set-role":
            with db.connect() as conn:
                set_role(conn, args.username, args.role)
            log.info("Role updated.")
        elif args.cmd == "force-logout":
            with db.connect() as conn:
                ended = force_logout(conn, args.username)
            log.info(
                "Ended %d login(s) for '%s'. Their agents stop syncing and recording "
                "at the next sync; they must log in again.",
                ended,
                normalize_username(args.username),
            )
    except UserError as exc:
        raise SystemExit(f"Error: {exc}") from None


if __name__ == "__main__":
    main()
