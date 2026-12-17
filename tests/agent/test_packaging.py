"""Packaging part B: build spec check, build-script dry runs, the frozen binary's
--help, the native-host stdin fallback and `setup`.
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from monitor_agent import __main__ as cli
from monitor_agent import __version__, configure, net, runtime
from monitor_agent.ingest import host_manifest as hm
from monitor_agent.ingest import native_host

AGENT = Path(__file__).resolve().parents[2] / "agent"
PACKAGING = AGENT / "packaging"
sys.path.insert(0, str(PACKAGING))
import build_config as bc
import check_build

COMMANDS = (
    "run",
    "setup",
    "configure",
    "login",
    "status",
    "register",
    "service",
    "native-host",
)


# ---------- spec check (required) ----------


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_build_check_passes_for_every_os(platform):
    assert check_build.check(platform, imports=False) == []


def test_build_check_imports_for_this_os():
    # This venv is the agent venv: it has this OS's deps + tkinter.
    assert check_build.check(sys.platform) == []


def test_build_check_reports_problems(monkeypatch):
    monkeypatch.setitem(bc.INSTALLER_FILES, "linux", ["linux/missing.sh"])
    assert "missing packaging/linux/missing.sh" in check_build.check(
        "linux", imports=False
    )


def test_fixed_chromium_id_matches_the_extension_key():
    manifest = json.loads(
        (AGENT.parent / "extension/chromium/manifest.json").read_text("utf-8")
    )
    assert (
        check_build.extension_id_from_key(manifest["key"]) == hm.CHROMIUM_EXTENSION_ID
    )


def test_versions_agree():
    assert bc.version() == __version__
    assert f'version = "{__version__}"' in (AGENT / "pyproject.toml").read_text()
    assert (
        bc.artifact_name("win32", "x64") == f"monitor-agent-{__version__}-windows-x64"
    )


def test_build_requirements_are_separate():
    build = (AGENT / "requirements-build.txt").read_text()
    assert "pyinstaller" in build.lower() and "-r requirements.txt" in build
    assert "pyinstaller" not in (AGENT / "requirements.txt").read_text().lower()


# ---------- build scripts: dry run / syntax (required) ----------


def _powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


@pytest.mark.skipif(
    sys.platform != "win32" or not _powershell(), reason="Windows build script"
)
def test_windows_build_dry_run(tmp_path):
    result = subprocess.run(
        [
            _powershell(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(PACKAGING / "build_windows.ps1"),
            "-DryRun",
            "-OutDir",
            str(tmp_path / "out"),
            "-Python",
            sys.executable,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Build check OK for win32" in out
    assert "(dry run)" in out and "PyInstaller" in out and "monitor_agent.spec" in out
    assert f"monitor-agent-{__version__}-windows-" in out
    assert not (tmp_path / "out").exists()  # a dry run builds nothing


def _bash() -> str | None:
    bash = shutil.which("bash")
    if not bash:
        return None
    try:  # on Windows, System32\bash.exe is WSL and may have no distribution
        ok = subprocess.run(
            [bash, "-c", "echo ok"],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bash if ok.stdout.strip() == "ok" else None


@pytest.mark.parametrize(
    "script", ["build_macos.sh", "build_linux.sh", "linux/install.sh"]
)
def test_shell_scripts_parse(script):
    bash = _bash()
    if not bash:
        pytest.skip("no usable bash")
    result = subprocess.run(
        [bash, "-n", str(PACKAGING / script)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("script", ["build_macos.sh", "build_linux.sh"])
def test_shell_build_scripts_steps(script):
    text = (PACKAGING / script).read_text(encoding="utf-8")
    for needle in (
        "--dry-run",
        "check_build.py",
        "--no-imports",
        "requirements-build.txt",
        "PyInstaller",
        "monitor_agent.spec",
        "native-host",
        "setup",
    ):
        assert needle in text, needle
    assert b"\r\n" not in (PACKAGING / script).read_bytes()  # must run on macOS/Linux


def test_shell_scripts_keep_lf_in_git():
    attributes = (AGENT.parent / ".gitattributes").read_text()
    assert "*.sh text eol=lf" in attributes


# ---------- the frozen binary (required; runs where a build exists) ----------


def _built_binary() -> Path | None:
    if os.environ.get("MONITOR_AGENT_BINARY"):
        return Path(os.environ["MONITOR_AGENT_BINARY"])
    family = bc.os_family(sys.platform)
    if family == "win32":
        root = (
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Monitor/build/dist/monitor-agent"
        )
        return root / "monitor-agent.exe"
    if family == "darwin":
        root = Path.home() / "Library/Caches/monitor-build/dist"
        return root / "Monitor Agent.app/Contents/MacOS/monitor-agent"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / (
        "monitor-build/dist/monitor-agent"
    )


def test_frozen_binary_help_lists_every_subcommand():
    binary = _built_binary()
    if not binary or not binary.exists():
        pytest.skip("no frozen build here (run packaging/build_<os> first)")
    out = subprocess.run(
        [str(binary), "--help"],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    for command in COMMANDS:
        assert f"  {command} " in out.stdout, command
    assert out.stdout.startswith("usage: monitor-agent ")
    version = subprocess.run(
        [str(binary), "--version"], check=False, capture_output=True, text=True
    )
    assert version.stdout.strip() == f"monitor-agent {__version__}"


# ---------- native host without a console (stdin fallback) ----------


def test_stdin_fallback_when_windowless(monkeypatch):
    pipe = io.BytesIO(b"frames")
    monkeypatch.setattr(sys, "stdin", None)  # what a windowless build starts with
    monkeypatch.setattr(native_host, "_stdin_from_os", lambda platform: pipe)
    assert native_host._binary_stdin() is pipe


def test_normal_stdin_is_used_when_present():
    class Console:
        buffer = io.BytesIO(b"x")

        def fileno(self) -> int:
            return 0

    assert native_host._binary_stdin(Console(), platform="linux") is Console.buffer


@pytest.mark.skipif(sys.platform != "win32", reason="Windows std handles")
def test_no_handle_gives_a_clear_error(monkeypatch):
    import ctypes

    monkeypatch.setattr(ctypes.windll.kernel32, "GetStdHandle", lambda n: -1)
    with pytest.raises(native_host.NoStdinError, match="console build"):
        native_host._stdin_from_os("win32")


def test_host_registration_uses_the_console_build(tmp_path):
    console, windowless = (
        tmp_path / "monitor-agent.exe",
        tmp_path / "monitor-agentw.exe",
    )
    console.write_bytes(b"")
    windowless.write_bytes(b"")
    assert runtime.console_executable(str(windowless)) == str(console)
    assert runtime.console_executable(str(console)) == str(console)
    assert runtime.console_executable("/opt/x/monitor-agent") == "/opt/x/monitor-agent"


# ---------- setup: what every installer runs ----------


@pytest.fixture
def steps(monkeypatch):
    done: list[str] = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr(configure, "needs_configuration", lambda: True)
    monkeypatch.setattr(
        configure, "configure_console", lambda: done.append("configure") or True
    )
    monkeypatch.setattr(cli, "_register", lambda args, prog: done.append("register"))
    monkeypatch.setattr(
        cli, "_service", lambda args, prog: done.append("service " + args[0])
    )
    return done


def test_setup_order(steps):
    cli.main(["setup"])
    assert steps == ["configure", "register", "service install"]


def test_setup_cancelled_installs_nothing(steps, monkeypatch):
    monkeypatch.setattr(configure, "configure_console", lambda: False)
    with pytest.raises(SystemExit):
        cli.main(["setup"])
    assert steps == []


def test_setup_with_url_skips_the_question(steps, monkeypatch):
    applied = []
    monkeypatch.setattr(
        configure,
        "apply",
        lambda url, ca=None, **kw: applied.append(url) or (Path(".env"), []),
    )
    cli.main(["setup", "--server-url", "https://monitor.example.com", "--no-register"])
    assert applied == ["https://monitor.example.com"]
    assert steps == ["service install"]


def test_setup_continues_without_browsers(steps, monkeypatch):
    def no_browser(args, prog):
        raise SystemExit("Error: No supported browser found")

    monkeypatch.setattr(cli, "_register", no_browser)
    cli.main(["setup"])
    assert steps == ["configure", "service install"]


def test_setup_refuses_to_run_from_the_disk_image(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert cli.setup_location_problem(
        "/Volumes/Monitor Agent/Monitor Agent.app/x", "darwin"
    )
    assert cli.setup_location_problem(
        "/private/var/folders/x/AppTranslocation/abc/d/Monitor Agent.app/x", "darwin"
    )
    assert (
        cli.setup_location_problem("/Applications/Monitor Agent.app/x", "darwin")
        is None
    )
    assert cli.setup_location_problem("/Volumes/x", "linux") is None


def test_double_click_runs_setup_first_then_the_agent(monkeypatch):
    seen = []
    for name, cmd in list(cli.COMMANDS.items()):
        monkeypatch.setitem(
            cli.COMMANDS,
            name,
            dataclasses.replace(cmd, handler=lambda a, p, n=name: seen.append((n, a))),
        )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(configure, "needs_configuration", lambda: True)
    cli.main([])
    monkeypatch.setattr(configure, "needs_configuration", lambda: False)
    cli.main([])
    assert seen == [("setup", []), ("run", ["--background"])]


def test_version_flag(capsys):
    cli.main(["--version"])
    assert capsys.readouterr().out.strip() == f"monitor-agent {__version__}"


# ---------- configure's reachability probe (real code path, mocked network) ----------


def _client_with(handler):
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def test_probe_accepts_any_answer(monkeypatch):
    monkeypatch.setattr(net, "make_client", _client_with(lambda r: httpx.Response(401)))
    assert configure.probe("https://monitor.example.com") is None


def test_probe_explains_untrusted_certificates(monkeypatch):
    def fail(request):
        raise httpx.ConnectError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed", request=request
        )

    monkeypatch.setattr(net, "make_client", _client_with(fail))
    assert "ca.pem" in configure.probe("https://10.0.0.5:8443")
