"""Packaging part A: one CLI for everything, frozen-aware paths, first-run
configure, and the native host / service pointing at the executable when frozen.
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import base64
import dataclasses
import sys
from pathlib import Path

import pytest

from monitor_agent import __main__ as cli
from monitor_agent import config, configure, runtime, service
from monitor_agent.ingest import register_host as rh

EXE = "/opt/Monitor/monitor-agent"
EXT_ID = "abcdefghijklmnopabcdefghijklmnop"
AGENT_DIR = Path(runtime.__file__).resolve().parents[2]


@pytest.fixture
def frozen(monkeypatch):
    """Pretend to be a PyInstaller executable."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", EXE)
    return EXE


@pytest.fixture
def calls(monkeypatch):
    """Replace every subcommand handler with a recorder."""
    seen: list[tuple[str, list[str], str]] = []
    for name, cmd in list(cli.COMMANDS.items()):

        def handler(args, prog, name=name):
            seen.append((name, args, prog))

        monkeypatch.setitem(
            cli.COMMANDS, name, dataclasses.replace(cmd, handler=handler)
        )
    return seen


# ---------- subcommand dispatch (required) ----------


@pytest.mark.parametrize(
    "argv, expected",
    [
        ([], ("run", [])),
        (["run", "--background"], ("run", ["--background"])),
        (
            ["--report", "--limit", "5"],
            ("run", ["--report", "--limit", "5"]),
        ),  # old style
        (["native-host"], ("native-host", [])),
        (["register", "--firefox"], ("register", ["--firefox"])),
        (["service", "install"], ("service", ["install"])),
        (["login"], ("login", [])),
        (["status"], ("status", [])),
        (["configure", "--show"], ("configure", ["--show"])),
        # a manifest pointing straight at the exe: only the browser's arguments
        (["chrome-extension://abc/"], ("native-host", ["chrome-extension://abc/"])),
        (
            ["/x/com.monitor.agent.json", "a@b"],
            ("native-host", ["/x/com.monitor.agent.json", "a@b"]),
        ),
    ],
)
def test_dispatch(argv, expected, calls):
    cli.main(argv)
    name, args, prog = calls[-1]
    assert (name, args) == expected
    assert prog.endswith(f" {name}")


def test_help_lists_every_subcommand(capsys):
    cli.main(["--help"])
    out = capsys.readouterr().out
    for name in (
        "run",
        "native-host",
        "register",
        "service",
        "login",
        "status",
        "configure",
    ):
        assert f"  {name} " in out


def test_frozen_prog_name_is_the_executable(frozen, calls):
    cli.main(["status"])
    assert calls[-1][2] == "monitor-agent status"


def test_old_module_entry_points_still_exist():
    from monitor_agent import auth, consent
    from monitor_agent.collector import loop
    from monitor_agent.ingest import native_host

    for module in (loop, auth, consent, native_host, rh, service, configure):
        assert callable(module.main)


def test_run_stops_when_first_run_setup_is_cancelled(monkeypatch):
    from monitor_agent import tray
    from monitor_agent.collector import loop

    ran: list[list[str]] = []
    trays: list[bool] = []
    monkeypatch.setattr(loop, "main", lambda args, prog=None: ran.append(args))
    monkeypatch.setattr(tray, "run", lambda verbose=False: trays.append(verbose))
    monkeypatch.setattr(configure, "ensure_configured", lambda background: False)
    cli.main(["run"])
    assert ran == [] and trays == []  # nothing configured -> nothing recorded
    monkeypatch.setattr(configure, "ensure_configured", lambda background: True)
    cli.main(["run", "--background"])
    assert trays and ran == []  # default: the tray (which supervises the loop)
    cli.main(["run", "--headless", "--background"])
    assert ran == [["--headless", "--background"]]


def test_run_falls_back_to_headless_without_a_tray(monkeypatch):
    from monitor_agent import tray
    from monitor_agent.collector import loop

    ran: list[list[str]] = []

    def no_tray(verbose=False):
        raise tray.TrayUnavailable("no display")

    monkeypatch.setattr(loop, "main", lambda args, prog=None: ran.append(args))
    monkeypatch.setattr(tray, "run", no_tray)
    monkeypatch.setattr(configure, "ensure_configured", lambda background: True)
    cli.main(["run", "--background"])
    assert ran and "--headless" in ran[0] and "--background" in ran[0]


# ---------- frozen vs unfrozen paths (required) ----------


def test_unfrozen_paths_are_the_checkout(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert not runtime.is_frozen()
    assert runtime.base_dir() == AGENT_DIR
    assert runtime.package_root() == AGENT_DIR
    assert config.BASE_DIR == AGENT_DIR  # this test run is unfrozen
    assert config.ENV_FILE == AGENT_DIR / ".env"


@pytest.mark.parametrize(
    "platform, env, expected",
    [
        (
            "win32",
            {"LOCALAPPDATA": "{home}/AppData/Local"},
            "{home}/AppData/Local/Monitor",
        ),
        ("darwin", {}, "{home}/Library/Application Support/Monitor"),
        ("linux", {}, "{home}/.config/monitor"),
        ("linux", {"XDG_CONFIG_HOME": "{home}/cfg"}, "{home}/cfg/monitor"),
    ],
)
def test_frozen_paths_use_the_app_folder(frozen, tmp_path, platform, env, expected):
    env = {k: v.format(home=tmp_path) for k, v in env.items()}
    base = runtime.base_dir(platform=platform, env=env, home=tmp_path)
    assert base == Path(expected.format(home=tmp_path))
    settings = config.load_settings(base)
    assert settings.token_store == base / "data" / "agent_state.db"
    assert settings.backup_dir == base / "data" / "backups"
    assert settings.agent_log == base / "data" / "logs" / "agent.log"
    assert settings.native_host_log.parent == base / "data" / "logs"


def test_frozen_package_root_is_the_bundle(frozen, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert runtime.package_root() == tmp_path
    assert runtime.prog() == "monitor-agent"


def test_launch_command(frozen):
    assert runtime.launch_command("run", ["--background"], "x.loop") == [
        EXE,
        "run",
        "--background",
    ]
    assert runtime.launch_command(
        "run", ["--background"], "x.loop", frozen=False, executable="py"
    ) == ["py", "-m", "x.loop", "--background"]


# ---------- native host targets the executable when frozen (required) ----------


def test_register_targets_the_executable_when_frozen(frozen, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    rh.main(["--browser", "chrome", "--extension-id", EXT_ID])
    launcher = rh.launcher_path("linux", tmp_path, {})
    text = launcher.read_text()
    assert text == f'#!/bin/sh\nexec "{EXE}" native-host "$@"\n'
    assert "-m" not in text and "python" not in text


def test_windows_launcher_when_frozen():
    exe = r"C:\Users\me\AppData\Local\Programs\Monitor\monitor-agent.exe"
    assert (
        rh.launcher_text("win32", exe, frozen=True)
        == f'@echo off\r\n"{exe}" native-host %*\r\n'
    )
    assert "-m monitor_agent.ingest.native_host" in rh.launcher_text("win32", "py.exe")


# ---------- background service runs the executable when frozen ----------


def frozen_paths(tmp_path: Path, exe: str = EXE) -> service.Paths:
    return service.Paths(
        python=exe,
        agent_dir=tmp_path / "app",
        home=tmp_path,
        log_dir=tmp_path / "logs",
        frozen=True,
    )


def test_service_files_run_the_executable_when_frozen(tmp_path):
    import plistlib

    p = frozen_paths(tmp_path)
    plist = plistlib.loads(service.launchd_plist(p))
    assert plist["ProgramArguments"] == [EXE, "run", "--background"]
    assert f'ExecStart="{EXE}" run --background' in service.systemd_unit(p)


def test_frozen_windows_service(tmp_path):
    exe = tmp_path / "monitor-agent.exe"
    exe.write_bytes(b"")
    (tmp_path / "monitor-agentw.exe").write_bytes(b"")  # the windowless copy
    p = frozen_paths(tmp_path, str(exe))
    run_calls: list[list[str]] = []

    def run(cmd):
        run_calls.append(list(cmd))
        return 0

    service.install("win32", p, run)
    cmd = run_calls[-1]
    script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
    assert str(tmp_path / "monitor-agentw.exe") in script  # no console at sign-in
    assert "-Argument 'run --background'" in script
    assert "Register-ScheduledTask -TaskName 'Monitor Agent'" in script
    service.stop("win32", p, run)
    assert run_calls[-1] == [str(exe), "run", "--headless", "--stop"]
    service.uninstall("win32", p, run)
    assert run_calls[-1] == ["schtasks", "/Delete", "/TN", "Monitor Agent", "/F"]


# ---------- first-run configure ----------


@pytest.fixture
def app_config(tmp_path, monkeypatch):
    """configure writes .env into tmp and reloads; the shared settings and the
    environment are restored afterwards."""
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv(config.SERVER_URL_KEY, "placeholder")  # restored at teardown
    monkeypatch.setenv(configure.CA_KEY, "")
    monkeypatch.delenv(config.SERVER_URL_KEY)
    before = dataclasses.asdict(config.settings)
    yield tmp_path
    for key, value in before.items():
        object.__setattr__(config.settings, key, value)


def test_normalize_url_and_warnings():
    assert (
        configure.normalize_url(" monitor.example.com/ ")
        == "https://monitor.example.com"
    )
    for bad in ("", "ftp://x", "https://x/?a=1"):
        with pytest.raises(configure.ConfigError):
            configure.normalize_url(bad)
    assert configure.url_warnings(
        "http://monitor.example.com"
    )  # plain http over internet
    assert (
        configure.url_warnings("http://192.168.1.20:8000") == []
    )  # LAN dev is allowed
    assert configure.url_warnings("https://monitor.example.com") == []


def test_update_env_keeps_other_lines():
    text = "# comment\nMONITOR_SERVER_URL=http://old\nPOLL_INTERVAL=2\n"
    out = configure.update_env_text(
        text, {"MONITOR_SERVER_URL": "https://new", "X": "1"}
    )
    assert out == "# comment\nMONITOR_SERVER_URL=https://new\nPOLL_INTERVAL=2\nX=1\n"


def test_configure_writes_app_env_and_copies_ca(app_config, tmp_path_factory):
    ca = tmp_path_factory.mktemp("downloads") / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    shared = config.settings
    assert configure.needs_configuration()
    env_file, warnings = configure.apply(
        "https://10.0.0.5:8443", ca, check=lambda url: None
    )
    assert env_file == app_config / ".env"
    text = env_file.read_text()
    assert "MONITOR_SERVER_URL=https://10.0.0.5:8443" in text
    assert "MONITOR_CA_FILE=./ca.pem" in text
    assert (app_config / "ca.pem").read_text() == ca.read_text()
    assert config.settings is shared  # updated in place for every importer
    assert shared.server_url == "https://10.0.0.5:8443"
    assert shared.ca_file == app_config / "ca.pem"
    assert warnings == []
    assert not configure.needs_configuration()


def test_unreachable_server_is_saved_with_a_warning(app_config):
    _, warnings = configure.apply(
        "https://monitor.example.com", check=lambda url: "Can't reach the server"
    )
    assert (
        "MONITOR_SERVER_URL=https://monitor.example.com"
        in (app_config / ".env").read_text()
    )
    assert any("Can't reach" in w for w in warnings)


def test_first_launch_asks_only_when_frozen_and_unset(app_config, monkeypatch, frozen):
    asked: list[str] = []
    monkeypatch.setattr(configure, "configure_gui", lambda: asked.append("gui") or True)
    monkeypatch.setattr(
        configure, "configure_console", lambda: asked.append("tty") or True
    )
    assert configure.ensure_configured(background=True)
    assert asked == ["gui"]
    monkeypatch.setenv(config.SERVER_URL_KEY, "https://monitor.example.com")
    assert configure.ensure_configured(background=True)
    assert asked == ["gui"]  # already configured: no prompt


def test_checkout_never_prompts(app_config, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(configure, "configure_gui", lambda: pytest.fail("prompted"))
    assert configure.ensure_configured(background=True)


def test_console_configure_cancels_on_closed_stdin(monkeypatch):
    saved = []
    monkeypatch.setattr(configure, "apply", lambda *a, **k: saved.append(a))

    def eof(_prompt):
        raise EOFError

    assert configure.configure_console(eof) is False
    assert saved == []


def test_login_help_needs_no_configuration(monkeypatch, capsys):
    monkeypatch.setattr(
        configure, "ensure_configured", lambda background: pytest.fail("asked")
    )
    with pytest.raises(SystemExit) as exc:
        cli.main(["login", "--help"])
    assert exc.value.code == 0
