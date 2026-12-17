"""One command for everything, so a single frozen executable can do it all.

    monitor-agent [run] [--background|--report|--stop|--force|-v]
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


def _run(args: list[str], prog: str) -> None:
    from monitor_agent import configure
    from monitor_agent.collector import loop

    stopping_or_reporting = any(
        a in ("--stop", "--report", "-h", "--help") for a in args
    )
    background = "--background" in args or sys.stderr is None or sys.stdin is None
    if not stopping_or_reporting and not configure.ensure_configured(background):
        return  # first-run setup cancelled: nothing configured, nothing recorded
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

        if action == "login" and not configure.ensure_configured(background=False):
            raise SystemExit(1)
        auth.main([action, *args], prog=prog.rsplit(" ", 1)[0])
        if action == "status":
            from monitor_agent import config

            print(f"Config:    {config.ENV_FILE}")
            print(f"Data:      {config.settings.token_store.parent}")
            if runtime.is_frozen():
                print(f"Program:   {sys.executable}")

    return handler


def _consent(args: list[str], prog: str) -> None:
    from monitor_agent import consent

    consent.main(args, prog=prog)


COMMANDS: dict[str, Command] = {
    "run": Command("record and sync (default; --background, --report, --stop)", _run),
    "configure": Command("set the server address and optional CA file", _configure),
    "login": Command(
        "log in (shows the consent notice first if needed)", _auth("login")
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
    name, rest = split(argv)
    COMMANDS[name].handler(rest, f"{prog} {name}")


if __name__ == "__main__":
    main()
