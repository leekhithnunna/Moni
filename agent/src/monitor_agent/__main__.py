"""One command for everything, so a single frozen executable can do it all.

    monitor-agent [run] [--background|--report|--stop|--force|-v]
    monitor-agent setup [--server-url URL] [--ca-file ca.pem]   # what installers run
    monitor-agent configure | login | logout | status | consent
    monitor-agent register ... | service ACTION | native-host

From a checkout the same commands are `python -m monitor_agent <command>`; the
old module entry points (python -m monitor_agent.collector.loop, .auth, ...)
still work: these subcommands call the very same main() functions.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

from monitor_agent import runtime


@dataclass(frozen=True)
class Command:
    summary: str
    handler: Callable[[list[str], str], None]  # (args, prog)


# Handlers import lazily: the native host must start fast and never load tkinter.


HEADLESS_FLAGS = ("--headless", "--stop", "--report", "--force", "-h", "--help")


def _run(args: list[str], prog: str) -> None:
    """`run` = the tray app (the normal way); `run --headless` = the console
    collector (also what the tray runs as its child)."""
    from monitor_agent import configure

    stopping_or_reporting = any(
        a in ("--stop", "--report", "-h", "--help") for a in args
    )
    background = "--background" in args or sys.stderr is None or sys.stdin is None
    if not stopping_or_reporting and not configure.ensure_configured(background):
        return  # first-run setup cancelled: nothing configured, nothing recorded
    if any(a in HEADLESS_FLAGS for a in args):
        _headless(args, prog)
        return
    from monitor_agent import tray

    try:
        code = tray.run(verbose="-v" in args or "--verbose" in args)
    except tray.TrayUnavailable as exc:
        print(f"No tray available ({exc}); running without one.", file=sys.stderr)
        _headless([*args, "--headless"], prog)
        return
    if code:
        raise SystemExit(code)


def _headless(args: list[str], prog: str) -> None:
    from monitor_agent.collector import loop

    loop.main(args, prog=prog)


def _native_host(args: list[str], prog: str) -> None:
    from monitor_agent.ingest import native_host

    native_host.main(args)  # args = what the browser passed (origin / manifest + id)


def _register(args: list[str], prog: str) -> None:
    from monitor_agent.ingest import register_host

    register_host.main(args, prog=prog)


def _service(args: list[str], prog: str) -> None:
    from monitor_agent import service

    service.main(args, prog=prog)


def _configure(args: list[str], prog: str) -> None:
    from monitor_agent import configure

    configure.main(args, prog=prog)


def _auth(action: str) -> Callable[[list[str], str], None]:
    def handler(args: list[str], prog: str) -> None:
        from monitor_agent import auth, configure

        if action == "login" and "--gui" in args:
            from monitor_agent import login_flow

            raise SystemExit(login_flow.main())  # the tray's consent + login window
        asking_help = "-h" in args or "--help" in args
        if (
            action in ("login", "signup")
            and not asking_help
            and not configure.ensure_configured(background=False)
        ):
            raise SystemExit(1)
        auth.main([action, *args], prog=prog.rsplit(" ", 1)[0])
        if action == "status":
            from monitor_agent import config

            print(f"Config:    {config.ENV_FILE}")
            print(f"Data:      {config.settings.token_store.parent}")
            if runtime.is_frozen():
                print(f"Program:   {sys.executable}")

    return handler


def _interactive() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def _say(text: str, error: bool = False) -> None:
    """Print; without a terminal (double-clicked app, installer) also show a box."""
    print(text, file=sys.stderr if error else sys.stdout)
    if _interactive():
        return
    from monitor_agent import gui

    try:
        gui.message(text, error)
    except gui.GuiUnavailable:
        pass


def setup_location_problem(
    executable: str | None = None, platform: str | None = None
) -> str | None:
    """macOS: the service must point at the app's final place, not the disk image
    or the randomised path Gatekeeper runs quarantined downloads from."""
    exe = executable or sys.executable
    if (platform or sys.platform) == "darwin" and runtime.is_frozen():
        if exe.startswith("/Volumes/") or "/AppTranslocation/" in exe:
            return (
                "Move “Monitor Agent” into the Applications folder first, then open it "
                "from there."
            )
    return None


def _setup(args: list[str], prog: str) -> None:
    import argparse
    from pathlib import Path

    from monitor_agent import configure

    parser = argparse.ArgumentParser(
        prog=prog,
        description="First-time setup: server address, browser host, background "
        "service (the tray app at every sign-in). The tray then shows the consent "
        "notice and the login; nothing is recorded before both.",
    )
    parser.add_argument("--server-url", help="skip the question (installers pass this)")
    parser.add_argument("--ca-file", type=Path, help="CA for a LAN test server")
    parser.add_argument(
        "--reconfigure", action="store_true", help="ask for the server again"
    )
    parser.add_argument("--no-register", action="store_true", help="skip browser tabs")
    parser.add_argument(
        "--no-service", action="store_true", help="don't install the service"
    )
    opts = parser.parse_args(args)
    base = prog.rsplit(" ", 1)[0]

    problem = setup_location_problem()
    if problem:
        _say(problem, error=True)
        raise SystemExit(1)

    # 1. Which server (writes .env; records nothing).
    if opts.server_url:
        try:
            _, warnings = configure.apply(opts.server_url, opts.ca_file)
        except configure.ConfigError as exc:
            _say(str(exc), error=True)
            raise SystemExit(1) from exc
        for warning in warnings:
            print("Warning:", warning)
    elif opts.reconfigure or configure.needs_configuration():
        ok = (
            configure.configure_console()
            if _interactive()
            else configure.configure_gui()
        )
        if not ok:
            _say("Setup cancelled. Nothing was installed and nothing is recorded.")
            raise SystemExit(1)

    # 2. Browser tabs: every installed browser, bundled extension ids. Optional.
    if not opts.no_register:
        try:
            _register([], f"{base} register")
        except SystemExit as exc:
            print(f"Browser tabs skipped: {exc}")

    # 3. Background service; starting it opens the consent notice, then the login.
    if not opts.no_service:
        try:
            _service(["install"], f"{base} service")
        except SystemExit as exc:
            _say(f"Installing the background service failed: {exc}", error=True)
            raise
        _say(
            "Monitor agent is set up and starts at every login.\n\n"
            "Next, a window shows the consent notice, then the login. Nothing is "
            "recorded until you accept it and log in. After that the Monitor icon in "
            "the system tray (menu bar on macOS) shows the state: Pause, Log out and "
            "Open dashboard are in its menu."
        )


def _consent(args: list[str], prog: str) -> None:
    from monitor_agent import consent

    consent.main(args, prog=prog)


COMMANDS: dict[str, Command] = {
    "run": Command(
        "start the tray app (default); --headless = console agent; --report, --stop",
        _run,
    ),
    "setup": Command(
        "first-time setup: configure + register + service install", _setup
    ),
    "configure": Command("set the server address and optional CA file", _configure),
    "login": Command(
        "log in (consent notice first if needed); --gui = in a window", _auth("login")
    ),
    "signup": Command(
        "new user: create your account (needs the admin's invite code)",
        _auth("signup"),
    ),
    "logout": Command("log out: recording and sync stop", _auth("logout")),
    "status": Command("show server, login state, buffer and folders", _auth("status")),
    "consent": Command("show or withdraw consent (--status, --withdraw)", _consent),
    "register": Command("register the browser native-messaging host", _register),
    "service": Command(
        "background service: install|start|stop|status|uninstall|show", _service
    ),
    "native-host": Command(
        "started by the browser extension (not for people)", _native_host
    ),
}


def usage(prog: str) -> str:
    width = max(map(len, COMMANDS))
    lines = [
        f"usage: {prog} [command] [options]",
        "",
        "Monitor agent: consent-based activity logger. Records nothing until you",
        "accept the notice and log in.",
        "",
        "commands:",
        *(f"  {name:<{width}}  {cmd.summary}" for name, cmd in COMMANDS.items()),
        "",
        f"With no command, `run` is used. `{prog} <command> --help` for its options.",
        f"`{prog} --version` prints the version.",
    ]
    return "\n".join(lines)


def started_by_browser(argv: list[str]) -> bool:
    """A manifest pointing straight at the executable gets only the browser's own
    arguments: chrome-extension://<id>/ (Chromium) or <manifest.json> <gecko id>."""
    return bool(argv) and (
        argv[0].startswith("chrome-extension://")
        or (len(argv) >= 2 and argv[0].lower().endswith(".json"))
    )


def split(argv: list[str]) -> tuple[str, list[str]]:
    """('run', argv) unless argv starts with a known command."""
    if argv and argv[0] in COMMANDS:
        return argv[0], argv[1:]
    if started_by_browser(argv):
        return "native-host", argv
    return "run", argv


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else list(argv)
    prog = runtime.prog()
    if argv[:1] in (["-h"], ["--help"], ["help"]):
        print(usage(prog))
        return
    if argv[:1] == ["--version"]:
        from monitor_agent import __version__

        print(f"monitor-agent {__version__}")
        return
    if not argv and runtime.is_frozen() and not _interactive():
        # Double-clicked app: first time -> setup; afterwards -> the background agent.
        from monitor_agent import configure

        argv = ["setup"] if configure.needs_configuration() else ["run", "--background"]
    name, rest = split(argv)
    COMMANDS[name].handler(rest, f"{prog} {name}")


if __name__ == "__main__":
    main()
