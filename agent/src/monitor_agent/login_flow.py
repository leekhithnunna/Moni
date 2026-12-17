"""Consent + login through dialogs (no console): the tray's "Log in", the first
run, and the headless background agent all use this one flow.

Consent first, always: the full notice must be accepted before the login form
appears. Declining or closing a dialog records nothing.
"""

from __future__ import annotations

import logging

from monitor_agent import auth, buffer, consent

log = logging.getLogger(__name__)


class ConsentDeclined(Exception):
    pass


def try_login(username: str, password: str) -> str | None:
    """For the login dialog: None on success, else the message to show."""
    if not username or not password:
        return "Enter your username and password."
    try:
        auth.login(username, password)
    except auth.AuthError as exc:
        return str(exc)
    log.info("Logged in as %s.", username.lower())
    return None


def try_register(
    username: str, password: str, repeat: str, invite_code: str
) -> str | None:
    """For the "Create account" form: create the account with the admin's invite
    code, then log in with it (recording starts, consent already given).
    None on success, else the message to show."""
    if not username or not password or not invite_code:
        return "Fill in username, password and the invite code."
    if password != repeat:
        return "The passwords don't match."
    try:
        created = auth.register(username, password, invite_code)
    except auth.AuthError as exc:
        return str(exc)
    log.info("Created account %s.", created)
    problem = try_login(created, password)
    if problem:
        return f"Account created, but logging in failed: {problem}"
    return None


def gui_consent_and_login() -> bool:
    """Show the consent notice (if not accepted yet), then the login form (if
    logged out). True when the agent ends up consented AND logged in.

    Raises ConsentDeclined if the notice was declined, and gui.GuiUnavailable
    if no window can be shown.
    """
    from monitor_agent import gui  # tkinter only when actually needed

    if not consent.has_consented():
        if not gui.ask_consent(consent.NOTICE):
            log.info("Consent declined in the dialog: nothing will be recorded.")
            raise ConsentDeclined
        buffer.set_consent(True)
        log.info("Consent recorded.")
    if auth.current_session() is None:
        gui.ask_login(buffer.get_state()["username"], try_login, try_register)
    return auth.current_session() is not None


def main() -> int:
    """`monitor-agent login --gui`: exit 0 logged in, 1 not, 2 consent declined,
    3 no window possible. The tray runs this as a child process."""
    from monitor_agent import gui

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    buffer.init_db()
    try:
        return 0 if gui_consent_and_login() else 1
    except ConsentDeclined:
        return 2
    except gui.GuiUnavailable as exc:
        log.error("Can't open the login window: %s", exc)
        return 3
