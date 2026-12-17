"""Agent login/logout and token storage.

    python -m monitor_agent.auth login [--username alice]
    python -m monitor_agent.auth logout
    python -m monitor_agent.auth status

The JWT is kept in agent_state.token. On Windows it is encrypted with DPAPI
(bound to this Windows account), so the copy Google Drive syncs, and the
startup backups, don't hold a usable token. Logout clears it.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import logging
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from monitor_agent import buffer, consent, net
from monitor_agent.config import settings

log = logging.getLogger(__name__)

_DPAPI_PREFIX = "dpapi:"
_PLAIN_PREFIX = "plain:"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class AuthError(Exception):
    pass


# ---------- token protection ----------


def protect(token: str) -> str:
    if sys.platform == "win32":
        import win32crypt

        blob = win32crypt.CryptProtectData(
            token.encode(), "monitor-agent", None, None, None, 0
        )
        return _DPAPI_PREFIX + base64.b64encode(blob).decode()
    log.warning("No OS keystore support on this platform: token stored unencrypted.")
    return _PLAIN_PREFIX + token


def unprotect(stored: str) -> str | None:
    if stored.startswith(_PLAIN_PREFIX):
        return stored[len(_PLAIN_PREFIX) :]
    if stored.startswith(_DPAPI_PREFIX) and sys.platform == "win32":
        import pywintypes
        import win32crypt

        try:
            _desc, data = win32crypt.CryptUnprotectData(
                base64.b64decode(stored[len(_DPAPI_PREFIX) :]), None, None, None, 0
            )
        except pywintypes.error:
            log.warning("Stored token can't be decrypted (another Windows account?).")
            return None
        return data.decode()
    return None


def token_expiry(token: str) -> float | None:
    """The JWT's exp claim (unverified: the server does the real check)."""
    try:
        payload_b64 = token.split(".")[1]
        payload = json.loads(
            base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4))
        )
        return float(payload["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        return None


# ---------- session ----------


def current_session(db_path: Path | None = None) -> tuple[str, str] | None:
    """(username, token) if logged in with a token that hasn't expired.

    An expired or unreadable token logs the agent out locally, which stops
    recording; the person has to log in again.
    """
    state = buffer.get_state(db_path)
    if not state["is_logged_in"] or not state["token"] or not state["username"]:
        return None
    token = unprotect(state["token"])
    expiry = token_expiry(token) if token else None
    if token is None or expiry is None or expiry <= time.time():
        log.warning("Login expired: recording stopped. Log in again to resume.")
        buffer.set_logged_out(db_path)
        return None
    return state["username"], token


def _warn_if_insecure(server_url: str) -> None:
    parsed = urlparse(server_url)
    if parsed.scheme != "https" and parsed.hostname not in _LOCAL_HOSTS:
        log.warning(
            "Sending your password over plain HTTP to %s. OK on your own LAN for testing; "
            "use https:// for anything else.",
            parsed.hostname,
        )


def login(
    username: str,
    password: str,
    client: httpx.Client | None = None,
    db_path: Path | None = None,
) -> str:
    """Log in to the server and store the token. Returns the role."""
    if not consent.has_consented(db_path):
        raise AuthError(
            "Accept the consent notice first: python -m monitor_agent.consent"
        )
    _warn_if_insecure(settings.server_url)
    own_client = client is None
    try:
        client = client or net.make_client()
    except (OSError, ssl.SSLError) as exc:
        raise AuthError(f"TLS setup failed: {exc}") from exc
    try:
        resp = client.post(
            f"{settings.server_url}/auth/login",
            json={
                "username": username,
                "password": password,
                "device_name": settings.device_name,
            },
        )
    except httpx.HTTPError as exc:
        raise AuthError(f"Can't reach {settings.server_url}: {exc}") from exc
    finally:
        if own_client:
            client.close()
    if resp.status_code == 401:
        raise AuthError("Invalid username or password.")
    if resp.status_code != 200:
        raise AuthError(f"Login failed: HTTP {resp.status_code} {resp.text[:200]}")
    data = resp.json()
    buffer.set_logged_in(username.strip().lower(), protect(data["token"]), db_path)
    return str(data["role"])


def register(
    username: str,
    password: str,
    invite_code: str,
    client: httpx.Client | None = None,
) -> str:
    """Create a new (role 'user') account on the server with the admin's invite
    code. Records nothing and doesn't log in; returns the stored username."""
    own_client = client is None
    try:
        client = client or net.make_client()
    except (OSError, ssl.SSLError) as exc:
        raise AuthError(f"TLS setup failed: {exc}") from exc
    try:
        resp = client.post(
            f"{settings.server_url}/auth/register",
            json={
                "username": username,
                "password": password,
                "invite_code": invite_code,
            },
        )
    except httpx.HTTPError as exc:
        raise AuthError(f"Can't reach {settings.server_url}: {exc}") from exc
    finally:
        if own_client:
            client.close()
    if resp.status_code == 201:
        return str(resp.json()["username"])
    if resp.status_code == 404:
        raise AuthError("This server is too old to create accounts: ask your admin.")
    try:
        detail = resp.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, str):
        raise AuthError(detail)
    raise AuthError(f"Creating the account failed: HTTP {resp.status_code}")


def logout(client: httpx.Client | None = None, db_path: Path | None = None) -> None:
    """Stop recording/syncing now; tell the server (best effort) to revoke the token."""
    session = current_session(db_path)
    buffer.set_logged_out(
        db_path
    )  # local logout first: recording stops even if offline
    if session is None:
        return
    own_client = client is None
    try:
        client = client or net.make_client()
    except (OSError, ssl.SSLError) as exc:
        log.warning("Logged out locally; TLS setup failed, token not revoked: %s", exc)
        return
    try:
        client.post(
            f"{settings.server_url}/auth/logout",
            headers={"Authorization": f"Bearer {session[1]}"},
        )
    except httpx.HTTPError as exc:
        log.warning(
            "Logged out locally; couldn't reach the server to revoke the token: %s", exc
        )
    finally:
        if own_client:
            client.close()


def prompt_login(db_path: Path | None = None) -> bool:
    """Interactive login. Returns True on success."""
    last = buffer.get_state(db_path)["username"]
    suffix = f" [{last}]" if last else ""
    username = input(f"Monitor username{suffix}: ").strip() or (last or "")
    password = getpass.getpass("Password: ")
    try:
        role = login(username, password, db_path=db_path)
    except AuthError as exc:
        print(f"Login failed: {exc}")
        return False
    print(f"Logged in as {username} ({role}). Recording starts while the agent runs.")
    return True


def prompt_signup() -> bool:
    """Interactive sign-up with the admin's invite code. Doesn't log in."""
    username = input("New username (an email works): ").strip()
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        print("The passwords don't match.")
        return False
    code = getpass.getpass("Invite code (from your admin): ").strip()
    try:
        created = register(username, password, code)
    except AuthError as exc:
        print(f"Could not create the account: {exc}")
        return False
    print(f"Account '{created}' created. Next: log in (monitor-agent login).")
    return True


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(prog=prog or "python -m monitor_agent.auth")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="log in (asks for consent first if needed)")
    sub.add_parser("signup", help="create your account with the admin's invite code")
    sub.add_parser("logout", help="log out: recording and sync stop")
    sub.add_parser("status", help="show login state")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    buffer.init_db()
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.cmd == "login":
        if not sys.stdin.isatty():
            raise SystemExit("Run this in an interactive terminal.")
        if not consent.ensure_consent(interactive=True):
            raise SystemExit(1)
        if not prompt_login():
            raise SystemExit(1)
    elif args.cmd == "signup":
        if not sys.stdin.isatty():
            raise SystemExit("Run this in an interactive terminal.")
        if not prompt_signup():
            raise SystemExit(1)
    elif args.cmd == "logout":
        logout()
        print("Logged out. Nothing is recorded or synced until you log in again.")
    else:
        state = buffer.get_state()
        session = current_session()
        total, unsynced = buffer.counts()
        print(f"Server:    {settings.server_url}")
        print(f"Device:    {settings.device_name}")
        print(f"Consented: {bool(state['consented'])}")
        if session:
            expiry = token_expiry(session[1])
            when = (
                time.strftime("%Y-%m-%d %H:%M", time.localtime(expiry))
                if expiry
                else "?"
            )
            print(f"Logged in: yes, as {session[0]} (token valid until {when})")
        else:
            print("Logged in: no")
        print(f"Buffer:    {total} events, {unsynced} waiting to sync")


if __name__ == "__main__":
    main()
