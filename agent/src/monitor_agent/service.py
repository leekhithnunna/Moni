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

All of them start the tray app, `python -m monitor_agent run --background` with
the agent venv's python (the one running this command) or `<exe> run --background`
in a frozen build (app folder as working directory); the tray runs the collector.
`install --headless` starts the bare collector instead (no tray): consent + login dialogs on
first run, nothing recorded until logged in, log in AGENT_LOG. Both launchd and
systemd stop with SIGTERM, which the agent handles like Ctrl+C. They restart it
only after a crash: declining consent exits 0 and stays stopped.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from monitor_agent import config, runtime

LABEL = "com.monitor.agent"
UNIT = "monitor-agent.service"
MODULE = "monitor_agent.collector.loop"
TASK_NAME = "Monitor Agent"  # Windows Task Scheduler (same name as the .ps1 uses)

Runner = Callable[[Sequence[str]], int]


def _run(cmd: Sequence[str]) -> int:
    print("$", " ".join(cmd))
    return subprocess.run(list(cmd), check=False).returncode


@dataclass(frozen=True)
class Paths:
    python: str  # the venv's python, or the frozen executable when frozen
    agent_dir: Path  # working directory: agent/ or the per-user app folder
    home: Path
    log_dir: Path
    frozen: bool = False
    headless: bool = False  # True = run the collector without the tray app


def default_paths() -> Paths:
    return Paths(
        python=sys.executable,
        agent_dir=config.BASE_DIR,
        home=Path.home(),
        log_dir=config.settings.agent_log.parent,
        frozen=runtime.is_frozen(),
    )


def agent_command(p: Paths, *args: str) -> list[str]:
    """The headless collector: `<python> -m monitor_agent.collector.loop ARGS`,
    or `<exe> run --headless ARGS` frozen (also used for --stop)."""
    if p.frozen:
        return [p.python, "run", "--headless", *args]
    return [p.python, "-m", MODULE, *args]


def start_command(p: Paths) -> list[str]:
    """What the service starts at login: the tray app (which runs the collector),
    or the bare collector with --headless."""
    if p.headless:
        return agent_command(p, "--background")
    if p.frozen:
        return [p.python, "run", "--background"]
    return [p.python, "-m", "monitor_agent", "run", "--background"]


# ---------- macOS: launchd ----------


def plist_path(p: Paths) -> Path:
    return p.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def launchd_plist(p: Paths) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": start_command(p),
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

    exe, *rest = start_command(p)

    return f"""[Unit]
Description=Monitor activity agent (consent-based; records nothing until you log in)
Documentation=https://github.com/leekhithnunna/Moni
After={target}
PartOf={target}

[Service]
Type=simple
WorkingDirectory={q(str(p.agent_dir))}
ExecStart={" ".join([q(exe), *rest])}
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
                "DBUS_SESSION_BUS_ADDRESS",  # tray icon + notifications
            ]
        )
        run(["systemctl", "--user", "daemon-reload"])
        if run(["systemctl", "--user", "enable", "--now", UNIT]) != 0:
            raise SystemExit("systemctl --user enable failed; see the message above.")
        print(f"Installed {path}. It starts now and with every graphical login.")
    elif platform == "win32" and p.frozen:
        _windows_frozen_install(run, p)
    elif platform == "win32":
        _windows_script(run, *(["-Headless"] if p.headless else []))
    else:
        raise SystemExit(f"No background service support on {platform}.")


def stop(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        # bootout sends SIGTERM and waits for the clean exit (unload until next login).
        run(["launchctl", "bootout", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "stop", UNIT])
    elif platform == "win32" and p.frozen:
        run(agent_command(p, "--stop"))  # graceful: the named stop event
    elif platform == "win32":
        _windows_script(run, "-Stop")


def start(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        run(["launchctl", "bootstrap", _gui_domain(), str(plist_path(p))])
        run(["launchctl", "kickstart", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "start", UNIT])
    elif platform == "win32":
        run(["schtasks", "/Run", "/TN", TASK_NAME])


def status(platform: str, p: Paths, run: Runner = _run) -> None:
    if platform == "darwin":
        run(["launchctl", "print", f"{_gui_domain()}/{LABEL}"])
    elif platform.startswith("linux"):
        run(["systemctl", "--user", "--no-pager", "status", UNIT])
    elif platform == "win32" and p.frozen:
        run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"])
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
    elif platform == "win32" and p.frozen:
        run(agent_command(p, "--stop"))
        run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    elif platform == "win32":
        _windows_script(run, "-Uninstall")
    print("Removed the background service. Your data and login state are unchanged.")


def windows_task_script(p: Paths) -> str:
    """PowerShell that registers the per-user at-logon task for a frozen build
    (same settings as scripts/install_agent_task.ps1, which isn't shipped)."""

    def ps(value: str) -> str:  # single-quoted PowerShell literal
        return "'" + value.replace("'", "''") + "'"

    exe = runtime.windowless_executable(p.python)  # no console window at sign-in
    args = " ".join(start_command(p)[1:])
    return f"""$ErrorActionPreference = 'Stop'
$user = "$env:USERDOMAIN\\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute {ps(exe)} -Argument {ps(args)} -WorkingDirectory {ps(str(p.agent_dir))}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName {ps(TASK_NAME)} -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Monitor activity agent (consent-based). Remove: monitor-agent service uninstall' -Force | Out-Null
Start-ScheduledTask -TaskName {ps(TASK_NAME)}
Write-Host "Registered and started '{TASK_NAME}' for $user (starts at every sign-in)."
"""


def _windows_frozen_install(run: Runner, p: Paths) -> None:
    script = windows_task_script(p)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    shell = shutil.which("pwsh") or "powershell"
    if run([shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]) != 0:
        raise SystemExit(
            "Registering the scheduled task failed; see the message above."
        )
    print(
        "If this is the first run, accept the notice and log in in the window that opens."
    )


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


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(prog=prog or "python -m monitor_agent.service")
    parser.add_argument(
        "action", choices=["install", "start", "stop", "status", "uninstall", "show"]
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="install: start the collector without the tray app (servers, no tray area)",
    )
    parser.add_argument(
        "--target",
        default="graphical-session.target",
        help="Linux: systemd target to start with (default: graphical-session.target; "
        "use default.target if your desktop doesn't start graphical-session.target)",
    )
    args = parser.parse_args(argv)
    p, platform = default_paths(), sys.platform
    if args.headless:
        p = dataclasses.replace(p, headless=True)
    if args.action == "show":
        if platform == "darwin":
            print(launchd_plist(p).decode())
        elif platform.startswith("linux"):
            print(systemd_unit(p, args.target))
        elif p.frozen:
            print(windows_task_script(p))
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
