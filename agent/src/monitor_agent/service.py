"""Run the agent in the background at login, on any OS.

    python -m monitor_agent.service install     # write + enable + start
    python -m monitor_agent.service stop        # graceful (flush, sync, exit)
    python -m monitor_agent.service start
    python -m monitor_agent.service status
    python -m monitor_agent.service uninstall   # stop + remove
    python -m monitor_agent.service show        # print the unit/plist, change nothing

- macOS: a launchd user agent, ~/Library/LaunchAgents/com.monitor.agent.plist,
  loaded with `launchctl bootstrap gui/<uid>` (unloaded with `bootout`).
- Linux: a systemd user service, ~/.config/systemd/user/monitor-agent.service,
  started with the graphical session (`systemctl --user enable --now`).
- Windows: calls scripts/install_agent_task.ps1 (Task Scheduler).

All of them run `python -m monitor_agent.collector.loop --background` with the
agent venv's python (the one running this command): consent + login dialogs on
first run, nothing recorded until logged in, log in AGENT_LOG. Both launchd and
systemd stop with SIGTERM, which the agent handles like Ctrl+C. They restart it
only after a crash: declining consent exits 0 and stays stopped.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from monitor_agent import config

LABEL = "com.monitor.agent"
UNIT = "monitor-agent.service"
MODULE = "monitor_agent.collector.loop"

Runner = Callable[[Sequence[str]], int]


def _run(cmd: Sequence[str]) -> int:
    print("$", " ".join(cmd))
    return subprocess.run(list(cmd), check=False).returncode


@dataclass(frozen=True)
class Paths:
    python: str
    agent_dir: Path
    home: Path
    log_dir: Path


def default_paths() -> Paths:
    return Paths(
        python=sys.executable,
        agent_dir=config.AGENT_ROOT,
        home=Path.home(),
        log_dir=config.settings.agent_log.parent,
    )


# ---------- macOS: launchd ----------


def plist_path(p: Paths) -> Path:
    return p.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def launchd_plist(p: Paths) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [p.python, "-m", MODULE, "--background"],
            "WorkingDirectory": str(p.agent_dir),
            "RunAtLoad": True,  # at every login (and when installed)
            # Restart after a crash only; a clean exit (stop, declined consent) stays down.
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 60,
            "ProcessType": "Interactive",  # may show the consent/login window
            "LimitLoadToSessionType": "Aqua",  # only in a logged-in GUI session
            "ExitTimeOutSeconds": 20,  # time to flush after SIGTERM
            "StandardOutPath": str(p.log_dir / "agent.launchd.log"),
            "StandardErrorPath": str(p.log_dir / "agent.launchd.log"),
        }
    )


def _gui_domain() -> str:
    return f"gui/{os.getuid()}"  # type: ignore[attr-defined]  # POSIX only


# ---------- Linux: systemd --user ----------


def unit_path(p: Paths) -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(p.home / ".config")
    return Path(config_home) / "systemd" / "user" / UNIT


def systemd_unit(p: Paths, target: str = "graphical-session.target") -> str:
    def q(value: str) -> str:  # systemd quoting for paths with spaces
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    return f"""[Unit]
Description=Monitor activity agent (consent-based; records nothing until you log in)
Documentation=https://github.com/leekhithnunna/Moni
After={target}
PartOf={target}

[Service]
Type=simple
WorkingDirectory={q(str(p.agent_dir))}
ExecStart={q(p.python)} -m {MODULE} --background
# SIGTERM = the agent's graceful stop (closes open events, final sync).
KillSignal=SIGTERM
TimeoutStopSec=20
# Restart after a crash only; a clean exit (stop, declined consent) stays down.
Restart=on-failure
RestartSec=60

[Install]
WantedBy={target}
"""


# ---------- commands ----------


def install(
    platform: str, p: Paths, run: Runner = _run, target: str | None = None
) -> None:
    p.log_dir.mkdir(parents=True, exist_ok=True)
    if platform == "darwin":
        path = plist_path(p)
        path.parent.mkdir(parents=True, exist_ok=True)
        run(["launchctl", "bootout", f"{_gui_domain()}/{LABEL}"])  # replace an old copy
        path.write_bytes(launchd_plist(p))
        if run(["launchctl", "bootstrap", _gui_domain(), str(path)]) != 0:
            raise SystemExit("launchctl bootstrap failed; see the message above.")
        print(f"Installed {path}. It starts now and at every login.")
    elif platform.startswith("linux"):
        path = unit_path(p)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(systemd_unit(p, target or "graphical-session.target"))
        # Hand the graphical session's variables to the user manager, so the
        # agent can find the X display (most desktops do this themselves).
        run(
            [
                "systemctl",
                "--user",
                "import-environment",
                "DISPLAY",
                "XAUTHORITY",
                "XDG_SESSION_TYPE",
                "WAYLAND_DISPLAY",
            ]
        )
        run(["systemctl", "--user", "daemon-reload"])
        if run(["systemctl", "--user", "enable", "--now", UNIT]) != 0:
            raise SystemExit("systemctl --user enable failed; see the message above.")
        print(f"Installed {path}. It starts now and with every graphical login.")
    elif platform == "win32":
        _windows_script(run)
    else:
        raise SystemExit(f"No background service support on {platform}.")


def stop(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        # bootout sends SIGTERM and waits for the clean exit (unload until next login).
        run(["launchctl", "bootout", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "stop", UNIT])
    elif platform == "win32":
        _windows_script(run, "-Stop")


def start(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        run(["launchctl", "bootstrap", _gui_domain(), str(plist_path(p))])
        run(["launchctl", "kickstart", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "start", UNIT])
    elif platform == "win32":
        run(["schtasks", "/Run", "/TN", "Monitor Agent"])


def status(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        run(["launchctl", "print", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "--no-pager", "status", UNIT])
    elif platform == "win32":
        _windows_script(run, "-Status")
    print(f"Agent log: {config.settings.agent_log}")


def uninstall(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        run(["launchctl", "bootout", f"{_gui_domain()}/{LABEL}"])
        plist_path(p).unlink(missing_ok=True)
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "disable", "--now", UNIT])
        unit_path(p).unlink(missing_ok=True)
        run(["systemctl", "--user", "daemon-reload"])
    elif platform == "win32":
        _windows_script(run, "-Uninstall")
    print("Removed the background service. Your data and login state are unchanged.")


def _windows_script(run: Runner, *flags: str) -> None:
    script = config.AGENT_ROOT / "scripts" / "install_agent_task.ps1"
    shell = shutil.which("pwsh") or "powershell"
    venv = str(Path(sys.executable).parent.parent)
    run(
        [
            shell,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-Venv",
            venv,
            *flags,
        ]
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m monitor_agent.service")
    parser.add_argument(
        "action", choices=["install", "start", "stop", "status", "uninstall", "show"]
    )
    parser.add_argument(
        "--target",
        default="graphical-session.target",
        help="Linux: systemd target to start with (default: graphical-session.target; "
        "use default.target if your desktop doesn't start graphical-session.target)",
    )
    args = parser.parse_args(argv)
    p, platform = default_paths(), sys.platform
    if args.action == "show":
        if platform == "darwin":
            print(launchd_plist(p).decode())
        elif platform.startswith("linux"):
            print(systemd_unit(p, args.target))
        else:
            print("Windows uses scripts/install_agent_task.ps1 (Task Scheduler).")
        return
    if args.action == "install":
        install(platform, p, target=args.target)
    else:
        {"start": start, "stop": stop, "status": status, "uninstall": uninstall}[
            args.action
        ](platform, p)


if __name__ == "__main__":
    main()
