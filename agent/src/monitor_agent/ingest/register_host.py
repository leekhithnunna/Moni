"""Register the browser native-messaging host on Windows, macOS or Linux.

    python -m monitor_agent.ingest.register_host          # every installed browser
    python -m monitor_agent.ingest.register_host --extension-id <32 letters a-p>
    python -m monitor_agent.ingest.register_host --firefox
    python -m monitor_agent.ingest.register_host --extension-id <id> --firefox
    python -m monitor_agent.ingest.register_host --uninstall
    python -m monitor_agent.ingest.register_host --list          # where files go

Run it with the agent venv's python: the launcher it writes starts the host with
that same interpreter. In a frozen build (`monitor-agent register ...`) the
launcher runs the executable itself: `<exe> native-host`. Per OS:

- macOS: a com.monitor.agent.json manifest in each browser's
  ~/Library/Application Support/<browser>/NativeMessagingHosts/
  (Firefox: ~/Library/Application Support/Mozilla/NativeMessagingHosts/).
- Linux: ~/.config/{google-chrome,chromium,microsoft-edge,BraveSoftware/Brave-Browser}
  /NativeMessagingHosts/ (Firefox: ~/.mozilla/native-messaging-hosts/).
- Windows: manifests in %LOCALAPPDATA%\\Monitor\\native-host\\ and HKCU registry
  keys pointing at them (same result as scripts/register_native_host.ps1).

Chromium browsers get "allowed_origins" (the extension id); Firefox gets
"allowed_extensions" (the gecko id) — see host_manifest.py. Both extensions have
fixed ids, so with no options every browser that looks installed (its profile
folder exists) is registered for the bundled extensions.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from monitor_agent import runtime
from monitor_agent.ingest import host_manifest as hm
from monitor_agent.ingest.native_host import HOST_NAME

CHROMIUM_BROWSERS = ("chrome", "chromium", "edge", "brave")
ALL_BROWSERS = (*CHROMIUM_BROWSERS, "firefox")

_MAC = "Library/Application Support"
_DIRS: dict[str, dict[str, str]] = {
    "darwin": {
        "chrome": f"{_MAC}/Google/Chrome/NativeMessagingHosts",
        "chromium": f"{_MAC}/Chromium/NativeMessagingHosts",
        "edge": f"{_MAC}/Microsoft Edge/NativeMessagingHosts",
        "brave": f"{_MAC}/BraveSoftware/Brave-Browser/NativeMessagingHosts",
        "firefox": f"{_MAC}/Mozilla/NativeMessagingHosts",
    },
    "linux": {
        "chrome": ".config/google-chrome/NativeMessagingHosts",
        "chromium": ".config/chromium/NativeMessagingHosts",
        "edge": ".config/microsoft-edge/NativeMessagingHosts",
        "brave": ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
        "firefox": ".mozilla/native-messaging-hosts",
    },
}
# A browser "looks installed" when this folder (relative to home) exists.
_PROFILE_ROOTS: dict[str, dict[str, str]] = {
    "darwin": {
        "chrome": f"{_MAC}/Google/Chrome",
        "chromium": f"{_MAC}/Chromium",
        "edge": f"{_MAC}/Microsoft Edge",
        "brave": f"{_MAC}/BraveSoftware/Brave-Browser",
        "firefox": f"{_MAC}/Firefox",
    },
    "linux": {
        "chrome": ".config/google-chrome",
        "chromium": ".config/chromium",
        "edge": ".config/microsoft-edge",
        "brave": ".config/BraveSoftware/Brave-Browser",
        "firefox": ".mozilla",
    },
}
WINDOWS_REGISTRY = {
    "chrome": r"Software\Google\Chrome\NativeMessagingHosts",
    "chromium": r"Software\Chromium\NativeMessagingHosts",
    "edge": r"Software\Microsoft\Edge\NativeMessagingHosts",
    "brave": r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    "firefox": r"Software\Mozilla\NativeMessagingHosts",
}


class RegisterError(ValueError):
    pass


def os_family(platform: str) -> str:
    if platform == "win32":
        return "win32"
    if platform == "darwin":
        return "darwin"
    if platform.startswith("linux"):
        return "linux"
    raise RegisterError(f"Native messaging registration isn't supported on {platform}.")


def install_dir(platform: str, home: Path, env: Mapping[str, str]) -> Path:
    """Where the launcher (and, on Windows, the manifests) live."""
    family = os_family(platform)
    if family == "win32":
        base = env.get("LOCALAPPDATA") or str(home / "AppData/Local")
        return Path(base) / "Monitor" / "native-host"
    if family == "darwin":
        return home / _MAC / "Monitor" / "native-host"
    data = env.get("XDG_DATA_HOME") or str(home / ".local/share")
    return Path(data) / "monitor" / "native-host"


HOST_MODULE = "monitor_agent.ingest.native_host"


def host_command(python: str, frozen: bool = False) -> list[str]:
    """What the launcher runs: `<exe> native-host` in a frozen build,
    `python -u -m monitor_agent.ingest.native_host` from a checkout."""
    return runtime.launch_command(
        "native-host",
        (),
        HOST_MODULE,
        frozen=frozen,
        executable=python,
        python_flags=("-u",),
    )


def launcher_text(platform: str, python: str, frozen: bool = False) -> str:
    """A tiny script the manifest points at (a manifest can't pass arguments)."""
    exe, *rest = host_command(python, frozen)
    args = " ".join(rest)
    if os_family(platform) == "win32":
        return f'@echo off\r\n"{exe}" {args} %*\r\n'
    return f'#!/bin/sh\nexec "{exe}" {args} "$@"\n'


def launcher_path(platform: str, home: Path, env: Mapping[str, str]) -> Path:
    name = (
        "monitor_native_host.cmd"
        if os_family(platform) == "win32"
        else "monitor_native_host.sh"
    )
    return install_dir(platform, home, env) / name


def manifest_path(
    browser: str, platform: str, home: Path, env: Mapping[str, str]
) -> Path:
    family = os_family(platform)
    if family == "win32":
        suffix = ".firefox.json" if browser == "firefox" else ".json"
        return install_dir(platform, home, env) / f"{HOST_NAME}{suffix}"
    return home / _DIRS[family][browser] / f"{HOST_NAME}.json"


def installed_browsers(platform: str, home: Path) -> list[str]:
    family = os_family(platform)
    if family == "win32":
        return ["chrome", "edge", "brave", "firefox"]  # registry keys are harmless
    roots = _PROFILE_ROOTS[family]
    return [b for b in ALL_BROWSERS if (home / roots[b]).is_dir()]


@dataclass
class Plan:
    platform: str
    launcher: Path
    launcher_text: str
    manifests: dict[Path, dict[str, Any]] = field(default_factory=dict)
    browsers: dict[str, Path] = field(default_factory=dict)  # browser -> its manifest
    registry: dict[str, str] = field(default_factory=dict)  # HKCU key -> manifest path


def make_plan(
    *,
    platform: str,
    home: Path,
    env: Mapping[str, str],
    python: str,
    extension_ids: list[str],
    browsers: list[str],
    gecko_id: str | None = None,
    frozen: bool = False,
) -> Plan:
    """Everything register() would write, without touching disk or registry."""
    family = os_family(platform)
    launcher = launcher_path(platform, home, env)
    plan = Plan(platform, launcher, launcher_text(platform, python, frozen))
    chromium = [b for b in browsers if b in CHROMIUM_BROWSERS]
    if chromium and not extension_ids:
        raise RegisterError(
            "Pass --extension-id for Chrome/Chromium/Edge/Brave "
            "(shown on chrome://extensions with Developer mode on)."
        )
    for browser in browsers:
        if browser == "firefox":
            manifest = hm.firefox_manifest(
                str(launcher), [gecko_id] if gecko_id else None
            )
        else:
            manifest = hm.chromium_manifest(str(launcher), extension_ids)
        path = manifest_path(browser, platform, home, env)
        plan.manifests[path] = manifest
        plan.browsers[browser] = path
        if family == "win32":
            plan.registry[f"{WINDOWS_REGISTRY[browser]}\\{HOST_NAME}"] = str(path)
    return plan


def _write_registry(key: str, value: str) -> None:  # pragma: no cover - Windows only
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
        winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, value)


def _delete_registry(key: str) -> bool:  # pragma: no cover - Windows only
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        return False
    return True


def apply(plan: Plan) -> None:
    plan.launcher.parent.mkdir(parents=True, exist_ok=True)
    newline = "" if plan.platform == "win32" else "\n"
    plan.launcher.write_text(plan.launcher_text, encoding="utf-8", newline=newline)
    if plan.platform != "win32":
        mode = plan.launcher.stat().st_mode
        plan.launcher.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    for path, manifest in plan.manifests.items():
        hm.write_manifest(path, manifest)
    for key, value in plan.registry.items():
        _write_registry(key, value)


def uninstall(
    platform: str, home: Path, env: Mapping[str, str], browsers: list[str]
) -> list[str]:
    """Remove manifests (and registry keys) for these browsers. Returns what went."""
    family = os_family(platform)
    removed: list[str] = []
    for browser in browsers:
        path = manifest_path(browser, platform, home, env)
        if family == "win32" and _delete_registry(
            f"{WINDOWS_REGISTRY[browser]}\\{HOST_NAME}"
        ):
            removed.append(f"{browser} registry key")
        if path.exists():
            path.unlink()
            removed.append(str(path))
    folder = install_dir(platform, home, env)
    if folder.is_dir() and not any(p.suffix == ".json" for p in folder.iterdir()):
        for leftover in folder.iterdir():
            leftover.unlink()
        folder.rmdir()
        removed.append(str(folder))
    return removed


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=prog or "python -m monitor_agent.ingest.register_host"
    )
    parser.add_argument(
        "--extension-id",
        action="append",
        default=[],
        help=f"Chromium extension id (repeatable; default: the bundled "
        f"{hm.CHROMIUM_EXTENSION_ID})",
    )
    parser.add_argument(
        "--firefox", action="store_true", help="also register for Firefox"
    )
    parser.add_argument(
        "--gecko-id", help="Firefox add-on id (default: the bundled one)"
    )
    parser.add_argument(
        "--browser",
        action="append",
        choices=ALL_BROWSERS,
        help="only these browsers (default: the ones that look installed)",
    )
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument(
        "--list", action="store_true", help="show the paths, write nothing"
    )
    args = parser.parse_args(argv)

    platform, home, env = sys.platform, Path.home(), os.environ
    try:
        if args.uninstall:
            browsers = args.browser or list(ALL_BROWSERS)
            removed = uninstall(platform, home, env, browsers)
            for item in removed:
                print(f"Removed {item}")
            if not removed:
                print("No browser host registration found; nothing to remove.")
            return
        explicit = bool(args.extension_id or args.firefox or args.gecko_id)
        if args.browser:
            browsers = list(args.browser)
        elif not explicit:
            # Plain `register`: every installed browser, with the bundled extensions.
            browsers = installed_browsers(platform, home)
        else:
            found = installed_browsers(platform, home)
            browsers = (
                [b for b in found if b in CHROMIUM_BROWSERS]
                if args.extension_id
                else []
            )
            if args.firefox or args.gecko_id:
                browsers.append("firefox")
        if not browsers:
            raise RegisterError(
                "No supported browser found (Chrome, Chromium, Edge, Brave, Firefox). "
                "Start the browser once, or name it with --browser."
            )
        plan = make_plan(
            platform=platform,
            home=home,
            env=env,
            # frozen: the console build itself (the host needs a real stdin)
            python=(
                runtime.console_executable() if runtime.is_frozen() else sys.executable
            ),
            extension_ids=args.extension_id or [hm.CHROMIUM_EXTENSION_ID],
            browsers=browsers,
            gecko_id=args.gecko_id,
            frozen=runtime.is_frozen(),
        )
    except (RegisterError, hm.ManifestError) as exc:
        raise SystemExit(f"Error: {exc}") from None

    if not args.list:
        apply(plan)
    verb = "Would write" if args.list else "Registered"
    for browser, path in plan.browsers.items():
        print(f"{verb} {browser:<8} {path}")
    for key in plan.registry:
        print(f"{verb} HKCU\\{key}")
    print(f"Launcher: {plan.launcher}")
    if not args.list:
        print("Now reload the extension (or restart the browser) so it reconnects.")


if __name__ == "__main__":
    main()
