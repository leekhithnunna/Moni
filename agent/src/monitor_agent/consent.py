"""First-run consent gate (CLAUDE.md rules 1-2).

Nothing can be recorded, and login is refused, until the person using this
machine has read the notice and agreed. Consent can be withdrawn at any time,
which also logs the agent out.

    python -m monitor_agent.consent              # show notice, ask to agree
    python -m monitor_agent.consent --status
    python -m monitor_agent.consent --withdraw
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from monitor_agent import buffer
from monitor_agent.config import settings

AGREE_PHRASE = "I agree"

NOTICE = f"""
==================================================================
  MONITOR: ACTIVITY LOGGING NOTICE
==================================================================
While you are LOGGED IN, this agent records on this computer:
  - which window is in focus, its title, and for how long
  - which apps are running (your Windows account only)
  - idle periods (no keyboard/mouse input), but never WHAT you type
  - browser tab titles/URLs, if you install the browser extension
  - commands from your PowerShell history file (secrets redacted;
    switch off with TERMINAL_LOGGING=off in agent/.env)

It does NOT record keystrokes, screenshots, or screen video.

The data is uploaded to: {settings.server_url}
You can see your own data there. THE SERVER'S ADMIN CAN SEE ALL
OF YOUR RECORDED ACTIVITY.

Nothing is recorded while you are logged out. You can log out at
any time (python -m monitor_agent.auth logout) or withdraw consent
(python -m monitor_agent.consent --withdraw).
==================================================================
"""


def has_consented(db_path: Path | None = None) -> bool:
    return bool(buffer.get_state(db_path)["consented"])


def prompt_for_consent(db_path: Path | None = None) -> bool:
    """Show the notice and ask. Returns True only if the person types the phrase."""
    print(NOTICE)
    try:
        answer = input(
            f'Type "{AGREE_PHRASE}" to accept, or anything else to decline: '
        )
    except EOFError:
        return False
    if answer.strip().lower() != AGREE_PHRASE.lower():
        print("Not accepted. Nothing will be recorded.")
        return False
    buffer.set_consent(True, db_path)
    print("Consent recorded. Next: python -m monitor_agent.auth login")
    return True


def ensure_consent(interactive: bool, db_path: Path | None = None) -> bool:
    """True if consent is on file, or was just given at an interactive prompt."""
    if has_consented(db_path):
        return True
    return interactive and prompt_for_consent(db_path)


def withdraw(db_path: Path | None = None) -> None:
    from monitor_agent import auth  # local import: auth imports this module

    auth.logout(db_path=db_path)
    buffer.set_consent(False, db_path)


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(prog=prog or "python -m monitor_agent.consent")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--status", action="store_true", help="show whether consent is on file"
    )
    group.add_argument(
        "--withdraw", action="store_true", help="withdraw consent and log out"
    )
    args = parser.parse_args(argv)
    buffer.init_db()

    if args.status:
        state = buffer.get_state()
        print(
            f"Consented: {bool(state['consented'])} (at {state.get('consented_at') or '-'})"
        )
    elif args.withdraw:
        withdraw()
        print("Consent withdrawn and logged out. Nothing will be recorded.")
    elif has_consented():
        print("Consent is already on file. Use --withdraw to withdraw it.")
    elif not sys.stdin.isatty():
        raise SystemExit(
            "Run this in an interactive terminal to read and accept the notice."
        )
    else:
        prompt_for_consent()


if __name__ == "__main__":
    main()
