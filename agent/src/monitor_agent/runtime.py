"""Where the agent runs from: a source checkout (python -m ...) or one frozen
executable (PyInstaller). Imports nothing from the package, so config can use it.

- Unfrozen: code, .env and data/ all live in the repo's agent/ folder (as before).
- Frozen: the code is inside the executable; .env, data/, logs and backups go
  to a per-user app folder:
    Windows  %LOCALAPPDATA%\\Monitor
    macOS    ~/Library/Application Support/Monitor
    Linux    $XDG_CONFIG_HOME/monitor (default ~/.config/monitor)
- Commands that other programs run for us (the background service, the browser's
  native host) come from launch_command(): `<exe> <subcommand>` when frozen,
  `python -m <module>` otherwise.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

APP_NAME = "Monitor"
# The Windows build ships a second, windowless copy for Task Scheduler (no console flash).
WINDOWLESS_SUFFIX = "w"
# Set by the tray for the collector it runs: the tray owns the dialogs and notifications.
TRAY_CHILD_ENV = "MONITOR_TRAY_CHILD"


def is_frozen() -> bool:
    """True inside a PyInstaller (or similar) executable."""
    return bool(getattr(sys, "frozen", False))


def package_root() -> Path:
    """Source checkout: the repo's agent/ folder. Frozen: the unpacked bundle."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2]


def app_dir(
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Per-user folder for .env + data when frozen."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()
    if platform == "win32":
        local = env.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(local) / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    config_home = env.get("XDG_CONFIG_HOME") or str(home / ".config")
    return Path(config_home) / APP_NAME.lower()


def base_dir(
    frozen: bool | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Where .env lives and relative paths (data/, logs, backups) resolve."""
    frozen = is_frozen() if frozen is None else frozen
    if frozen:
        return app_dir(platform, env, home)
    return Path(__file__).resolve().parents[2]


def prog() -> str:
    """How to call us in help text: 'monitor-agent' or 'python -m monitor_agent'."""
    if is_frozen():
        return Path(sys.executable).stem
    return "python -m monitor_agent"


def launch_command(
    subcommand: str,
    args: Sequence[str] = (),
    module: str = "monitor_agent",
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    python_flags: Sequence[str] = (),
) -> list[str]:
    """The command line another program (launchd, systemd, a browser) runs.

    Frozen: [exe, subcommand, *args]. Unfrozen: [python, *flags, -m, module, *args]
    where module is the existing module for that job (behaviour unchanged).
    """
    frozen = is_frozen() if frozen is None else frozen
    exe = executable or sys.executable
    if frozen:
        return [exe, subcommand, *args]
    return [exe, *python_flags, "-m", module, *args]


def windowless_executable(executable: str | None = None) -> str:
    """Frozen Windows: monitor-agentw.exe next to monitor-agent.exe if shipped."""
    exe = Path(executable or sys.executable)
    sibling = exe.with_name(exe.stem + WINDOWLESS_SUFFIX + exe.suffix)
    return (
        str(sibling) if exe.suffix.lower() == ".exe" and sibling.exists() else str(exe)
    )


def console_executable(executable: str | None = None) -> str:
    """Frozen Windows: the console build (monitor-agent.exe) even when called from
    the windowless copy. The browser host needs it: a windowless program gets no
    sys.stdin, and stdin is the native-messaging channel."""
    original = executable or sys.executable
    exe = Path(original)
    if exe.suffix.lower() == ".exe" and exe.stem.endswith(WINDOWLESS_SUFFIX):
        sibling = exe.with_name(exe.stem[: -len(WINDOWLESS_SUFFIX)] + exe.suffix)
        if sibling.exists():
            return str(sibling)
    return original
