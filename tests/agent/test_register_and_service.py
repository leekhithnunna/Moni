"""Cross-platform part B: native-host registration (manifest shape + location
per OS) and the background service definitions (launchd / systemd / Windows).
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import dataclasses
import json
import os
import plistlib
import sys
from pathlib import Path, PurePosixPath

import pytest

from monitor_agent import service
from monitor_agent.ingest import host_manifest as hm
from monitor_agent.ingest import register_host as rh

EXT_ID = "abcdefghijklmnopabcdefghijklmnop"
PY = "/home/me/.local/share/monitor/venvs/agent/bin/python"


def plan_for(platform, home, browsers, env=None, **kw):
    return rh.make_plan(
        platform=platform,
        home=home,
        env=env or {},
        python=PY,
        extension_ids=[EXT_ID],
        browsers=browsers,
        **kw,
    )


# ---------- manifest shape + path per OS (required) ----------


def test_macos_manifest_paths_and_shape(tmp_path):
    plan = plan_for("darwin", tmp_path, ["chrome", "edge", "brave", "firefox"])
    support = tmp_path / "Library/Application Support"
    assert plan.browsers == {
        "chrome": support / "Google/Chrome/NativeMessagingHosts/com.monitor.agent.json",
        "edge": support / "Microsoft Edge/NativeMessagingHosts/com.monitor.agent.json",
        "brave": support
        / "BraveSoftware/Brave-Browser/NativeMessagingHosts/com.monitor.agent.json",
        "firefox": support / "Mozilla/NativeMessagingHosts/com.monitor.agent.json",
    }
    launcher = support / "Monitor/native-host/monitor_native_host.sh"
    assert plan.launcher == launcher
    chrome = plan.manifests[plan.browsers["chrome"]]
    assert chrome == {
        "name": "com.monitor.agent",
        "description": hm.DESCRIPTION,
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{EXT_ID}/"],
    }
    firefox = plan.manifests[plan.browsers["firefox"]]
    assert firefox["allowed_extensions"] == [hm.FIREFOX_EXTENSION_ID]
    assert "allowed_origins" not in firefox
    assert plan.registry == {}  # no registry outside Windows


def test_linux_manifest_paths_and_shape(tmp_path):
    plan = plan_for(
        "linux",
        tmp_path,
        ["chrome", "chromium", "edge", "brave", "firefox"],
        env={"XDG_DATA_HOME": str(tmp_path / "data")},
    )
    name = "com.monitor.agent.json"
    assert plan.browsers == {
        "chrome": tmp_path / ".config/google-chrome/NativeMessagingHosts" / name,
        "chromium": tmp_path / ".config/chromium/NativeMessagingHosts" / name,
        "edge": tmp_path / ".config/microsoft-edge/NativeMessagingHosts" / name,
        "brave": tmp_path
        / ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts"
        / name,
        "firefox": tmp_path / ".mozilla/native-messaging-hosts" / name,
    }
    assert plan.launcher == tmp_path / "data/monitor/native-host/monitor_native_host.sh"
    for browser in ("chrome", "chromium", "edge", "brave"):
        manifest = plan.manifests[plan.browsers[browser]]
        assert manifest["allowed_origins"] == [f"chrome-extension://{EXT_ID}/"]
        assert manifest["path"] == str(plan.launcher)  # absolute path, as required
    assert plan.launcher_text == (
        f'#!/bin/sh\nexec "{PY}" -u -m monitor_agent.ingest.native_host "$@"\n'
    )


def test_windows_plan_uses_registry_keys(tmp_path):
    local = tmp_path / "Local"
    plan = rh.make_plan(
        platform="win32",
        home=tmp_path,
        env={"LOCALAPPDATA": str(local)},
        python=r"C:\venv\Scripts\python.exe",
        extension_ids=[EXT_ID],
        browsers=["chrome", "edge", "firefox"],
    )
    folder = local / "Monitor/native-host"
    assert plan.launcher == folder / "monitor_native_host.cmd"
    assert plan.registry == {
        r"Software\Google\Chrome\NativeMessagingHosts\com.monitor.agent": str(
            folder / "com.monitor.agent.json"
        ),
        r"Software\Microsoft\Edge\NativeMessagingHosts\com.monitor.agent": str(
            folder / "com.monitor.agent.json"
        ),
        r"Software\Mozilla\NativeMessagingHosts\com.monitor.agent": str(
            folder / "com.monitor.agent.firefox.json"
        ),
    }
    assert plan.launcher_text.startswith("@echo off\r\n")


def test_chromium_needs_an_extension_id(tmp_path):
    with pytest.raises(rh.RegisterError, match="extension-id"):
        rh.make_plan(
            platform="linux",
            home=tmp_path,
            env={},
            python=PY,
            extension_ids=[],
            browsers=["chrome"],
        )


def test_unsupported_os_is_refused(tmp_path):
    with pytest.raises(rh.RegisterError):
        plan_for("freebsd14", tmp_path, ["chrome"])


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_register_cli_writes_only_installed_browsers(
    platform, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    # Only Chrome and Firefox look installed.
    roots = rh._PROFILE_ROOTS[platform]
    (tmp_path / roots["chrome"]).mkdir(parents=True)
    (tmp_path / roots["firefox"]).mkdir(parents=True)

    rh.main(["--extension-id", EXT_ID, "--firefox"])

    chrome = rh.manifest_path("chrome", platform, tmp_path, {})
    firefox = rh.manifest_path("firefox", platform, tmp_path, {})
    assert json.loads(chrome.read_text())["allowed_origins"] == [
        f"chrome-extension://{EXT_ID}/"
    ]
    assert json.loads(firefox.read_text())["allowed_extensions"] == [
        hm.FIREFOX_EXTENSION_ID
    ]
    assert not rh.manifest_path("edge", platform, tmp_path, {}).exists()
    launcher = rh.launcher_path(platform, tmp_path, {})
    assert launcher.read_text().startswith("#!/bin/sh\n")
    if os.name != "nt":  # Windows can't show POSIX exec bits
        assert launcher.stat().st_mode & 0o111
    assert "Registered chrome" in capsys.readouterr().out

    rh.main(["--uninstall"])
    assert not chrome.exists() and not firefox.exists() and not launcher.exists()


def test_register_cli_needs_something_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(SystemExit, match="No supported browser found"):
        rh.main([])  # nothing installed in an empty home


def test_plain_register_uses_the_bundled_extensions(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    for browser in ("brave", "firefox"):
        (tmp_path / rh._PROFILE_ROOTS["linux"][browser]).mkdir(parents=True)
    rh.main([])
    brave = json.loads(rh.manifest_path("brave", "linux", tmp_path, {}).read_text())
    firefox = json.loads(rh.manifest_path("firefox", "linux", tmp_path, {}).read_text())
    assert brave["allowed_origins"] == [
        f"chrome-extension://{hm.CHROMIUM_EXTENSION_ID}/"
    ]
    assert firefox["allowed_extensions"] == [hm.FIREFOX_EXTENSION_ID]
    assert not rh.manifest_path("chrome", "linux", tmp_path, {}).exists()


def test_list_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    rh.main(["--browser", "chrome", "--extension-id", EXT_ID, "--list"])
    assert "Would write chrome" in capsys.readouterr().out
    assert not any(tmp_path.rglob("*.json"))


# ---------- background services ----------


def paths(tmp_path: Path) -> service.Paths:
    return service.Paths(
        python="/opt/venv/bin/python",
        agent_dir=tmp_path / "Monitor agent",
        home=tmp_path,
        log_dir=tmp_path / "logs",
    )


class Recorder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, cmd) -> int:
        self.calls.append(list(cmd))
        return 0


def test_launchd_plist_runs_background_agent_and_stops_cleanly(tmp_path):
    p = paths(tmp_path)
    plist = plistlib.loads(service.launchd_plist(p))
    assert plist["Label"] == "com.monitor.agent"
    # Default: the tray app (which supervises the headless collector).
    assert plist["ProgramArguments"] == [
        "/opt/venv/bin/python",
        "-m",
        "monitor_agent",
        "run",
        "--background",
    ]
    headless = plistlib.loads(
        service.launchd_plist(dataclasses.replace(p, headless=True))
    )
    assert headless["ProgramArguments"] == [
        "/opt/venv/bin/python",
        "-m",
        "monitor_agent.collector.loop",
        "--background",
    ]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {
        "SuccessfulExit": False
    }  # no restart after decline/stop
    assert plist["WorkingDirectory"] == str(tmp_path / "Monitor agent")
    assert plist["LimitLoadToSessionType"] == "Aqua"


def test_systemd_unit_runs_background_agent_and_stops_cleanly(tmp_path):
    p = dataclasses.replace(
        paths(tmp_path), agent_dir=PurePosixPath("/home/me/Monitor agent")
    )
    unit = service.systemd_unit(p)
    assert 'ExecStart="/opt/venv/bin/python" -m monitor_agent run --background' in unit
    headless = service.systemd_unit(dataclasses.replace(p, headless=True))
    assert (
        'ExecStart="/opt/venv/bin/python" -m monitor_agent.collector.loop --background'
        in headless
    )
    assert 'WorkingDirectory="/home/me/Monitor agent"' in unit  # quoted: has a space
    assert "KillSignal=SIGTERM" in unit and "Restart=on-failure" in unit
    assert "WantedBy=graphical-session.target" in unit
    assert "WantedBy=default.target" in service.systemd_unit(
        paths(tmp_path), "default.target"
    )


def test_linux_install_and_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    p, run = paths(tmp_path), Recorder()
    service.install("linux", p, run)
    unit = tmp_path / "cfg/systemd/user/monitor-agent.service"
    assert unit.read_text() == service.systemd_unit(p)
    assert ["systemctl", "--user", "daemon-reload"] in run.calls
    imported = next(c for c in run.calls if "import-environment" in c)
    assert "DBUS_SESSION_BUS_ADDRESS" in imported  # tray + notifications need the bus
    assert [
        "systemctl",
        "--user",
        "enable",
        "--now",
        "monitor-agent.service",
    ] in run.calls
    service.stop("linux", p, run)
    assert run.calls[-1] == ["systemctl", "--user", "stop", "monitor-agent.service"]
    service.uninstall("linux", p, run)
    assert not unit.exists()
    assert [
        "systemctl",
        "--user",
        "disable",
        "--now",
        "monitor-agent.service",
    ] in run.calls


def test_macos_install_and_uninstall(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_gui_domain", lambda: "gui/501")
    p, run = paths(tmp_path), Recorder()
    service.install("darwin", p, run)
    plist = tmp_path / "Library/LaunchAgents/com.monitor.agent.plist"
    assert plistlib.loads(plist.read_bytes())["Label"] == "com.monitor.agent"
    assert ["launchctl", "bootstrap", "gui/501", str(plist)] in run.calls
    service.stop("darwin", p, run)
    assert run.calls[-1] == ["launchctl", "bootout", "gui/501/com.monitor.agent"]
    service.uninstall("darwin", p, run)
    assert not plist.exists()


def test_windows_delegates_to_the_task_script(tmp_path):
    run = Recorder()
    service.stop("win32", paths(tmp_path), run)
    cmd = run.calls[-1]
    assert cmd[-1] == "-Stop" and cmd[cmd.index("-File") + 1].endswith(
        "install_agent_task.ps1"
    )
