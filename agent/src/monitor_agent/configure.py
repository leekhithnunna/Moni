"""Point the agent at a server: MONITOR_SERVER_URL (+ an optional CA file).

    monitor-agent configure                                  # asks
    monitor-agent configure --server-url https://monitor.example.com
    monitor-agent configure --server-url https://10.0.0.5:8443 --ca-file ~/Downloads/ca.pem
    monitor-agent configure --show
    monitor-agent configure --gui                            # small window

Writes the keys into the .env of the agent's base folder (agent/.env from a
checkout; the per-user app folder in a frozen build), keeping every other line.
A CA file is copied next to .env as ca.pem, so deleting the download is fine.
Configuring records nothing; consent and login still come first.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from monitor_agent import config, net, runtime

log = logging.getLogger(__name__)

CA_KEY = "MONITOR_CA_FILE"
CA_COPY_NAME = "ca.pem"
PROBE_PATH = "/api/me"  # any route works: 401 still proves the server answers

Prober = Callable[[str], str | None]


class ConfigError(ValueError):
    pass


def normalize_url(raw: str) -> str:
    """'monitor.example.com' -> 'https://monitor.example.com'; reject other schemes."""
    url = raw.strip().rstrip("/")
    if not url:
        raise ConfigError("Enter the server address you were given.")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"Not a web address: {raw.strip()!r} (expected https://...)")
    if parts.query or parts.fragment:
        raise ConfigError("Use just the server address, without ?query or #fragment.")
    return url


def is_local_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith((".local", ".lan", ".home.arpa"))
    return ip.is_loopback or ip.is_private or ip.is_link_local


def url_warnings(url: str) -> list[str]:
    parts = urlsplit(url)
    if parts.scheme == "http" and not is_local_host(parts.hostname or ""):
        return [
            (
                "This address uses plain http:// over the internet: your login and "
                "activity would travel unencrypted. Ask for the https:// address."
            )
        ]
    return []


def update_env_text(text: str, updates: Mapping[str, str]) -> str:
    """Set KEY=value lines in .env text, keeping comments and other keys."""
    pending = dict(updates)
    out: list[str] = []
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in pending and not line.lstrip().startswith("#"):
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    out.extend(f"{key}={value}" for key, value in pending.items())
    return "\n".join(out) + "\n"


def write_config(
    server_url: str,
    ca_file: Path | None = None,
    *,
    clear_ca: bool = False,
    base: Path | None = None,
) -> Path:
    """Validate, copy the CA, write .env. Returns the .env path."""
    base = base or config.BASE_DIR
    url = normalize_url(server_url)
    updates = {config.SERVER_URL_KEY: url}
    if ca_file is not None:
        source = Path(ca_file).expanduser()
        if not source.is_file():
            raise ConfigError(f"CA file not found: {source}")
        base.mkdir(parents=True, exist_ok=True)
        target = base / CA_COPY_NAME
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        updates[CA_KEY] = f"./{CA_COPY_NAME}"
    elif clear_ca:
        updates[CA_KEY] = ""
    env_file = base / ".env"
    base.mkdir(parents=True, exist_ok=True)
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    env_file.write_text(update_env_text(existing, updates), encoding="utf-8")
    return env_file


def probe(url: str) -> str | None:
    """None if the server answers over the (now configured) TLS settings, else why not."""
    try:
        with net.make_client() as client:
            client.get(url + PROBE_PATH)
    except httpx.ConnectError as exc:
        text = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in text:
            return (
                "The server's certificate isn't trusted. For a LAN test server, "
                "pass the ca.pem you were given (--ca-file)."
            )
        return f"Can't reach the server: {text}"
    except httpx.HTTPError as exc:
        return f"Can't reach the server: {exc}"
    return None


def apply(
    server_url: str,
    ca_file: Path | None = None,
    *,
    clear_ca: bool = False,
    check: Prober | None = probe,
) -> tuple[Path, list[str]]:
    """write_config + reload settings + optional reachability check.
    Returns (.env path, warnings)."""
    env_file = write_config(server_url, ca_file, clear_ca=clear_ca)
    config.reload()
    warnings = url_warnings(config.settings.server_url)
    if check is not None:
        problem = check(config.settings.server_url)
        if problem:
            warnings.append(problem + " (saved anyway; fix it and run configure again)")
    return env_file, warnings


def needs_configuration() -> bool:
    return not config.server_url_configured()


def configure_console(ask: Callable[[str], str] = input) -> bool:
    """Ask in the console. False (nothing saved) if cancelled or stdin is closed."""
    try:
        return _configure_console(ask)
    except (EOFError, KeyboardInterrupt):
        print()
        print("Cancelled: nothing saved, nothing recorded.")
        return False


def _configure_console(ask: Callable[[str], str]) -> bool:
    current = config.settings.server_url if config.server_url_configured() else ""
    while True:
        hint = f" [{current}]" if current else ""
        raw = ask(f"Server address{hint}: ").strip() or current
        try:
            url = normalize_url(raw)
            break
        except ConfigError as exc:
            print(exc)
    ca_raw = ask("CA file for a LAN test server (Enter = none): ").strip().strip('"')
    try:
        env_file, warnings = apply(url, Path(ca_raw) if ca_raw else None)
    except ConfigError as exc:
        print(exc)
        return False
    for warning in warnings:
        print("Warning:", warning)
    print(f"Saved to {env_file}")
    return True


def configure_gui() -> bool:
    from monitor_agent import gui

    current = config.settings.server_url if config.server_url_configured() else ""

    warned: dict[str, tuple[str, str]] = {}

    def try_save(url: str, ca: str) -> str | None:
        try:
            _, warnings = apply(url, Path(ca) if ca else None)
        except ConfigError as exc:
            return str(exc)
        for warning in warnings:
            log.warning("%s", warning)
        if warnings and warned.get("last") != (url, ca):
            warned["last"] = (url, ca)  # a second Save with the same values keeps it
            return " ".join(warnings) + "\nClick Save again to keep it anyway."
        return None

    try:
        return gui.ask_server(current, try_save)
    except gui.GuiUnavailable as exc:
        log.error(
            "Can't open the setup window (%s); run `configure` in a terminal.", exc
        )
        return False


def ensure_configured(background: bool) -> bool:
    """Frozen first launch: ask for the server before anything else. A checkout
    keeps its old default (localhost) so development is unchanged."""
    if not runtime.is_frozen() or not needs_configuration():
        return True
    if background or not (sys.stdin and sys.stdin.isatty()):
        return configure_gui()
    print("First run: which Monitor server should this agent use?")
    return configure_console()


def show() -> None:
    state = "set" if config.server_url_configured() else "not set (using the default)"
    print(f"Config file: {config.ENV_FILE}")
    print(f"Server:      {config.settings.server_url}  [{state}]")
    print(f"CA file:     {config.settings.ca_file or '(system certificates)'}")
    print(f"Data folder: {config.settings.token_store.parent}")


def main(argv: list[str] | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=prog or "python -m monitor_agent configure",
        description="Set the server address (and a CA file for a LAN test server).",
    )
    parser.add_argument("--server-url", help="e.g. https://monitor.example.com")
    ca = parser.add_mutually_exclusive_group()
    ca.add_argument(
        "--ca-file", type=Path, help="extra CA certificate to trust (ca.pem)"
    )
    ca.add_argument(
        "--no-ca", action="store_true", help="trust system certificates only"
    )
    parser.add_argument("--gui", action="store_true", help="ask in a window")
    parser.add_argument(
        "--show", action="store_true", help="print the current settings"
    )
    parser.add_argument(
        "--no-check", action="store_true", help="don't test that the server answers"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.show:
        show()
        return
    if args.server_url:
        try:
            env_file, warnings = apply(
                args.server_url,
                args.ca_file,
                clear_ca=args.no_ca,
                check=None if args.no_check else probe,
            )
        except ConfigError as exc:
            raise SystemExit(str(exc)) from exc
        for warning in warnings:
            print("Warning:", warning)
        print(f"Saved to {env_file}")
        show()
        return
    ok = configure_gui() if args.gui else configure_console()
    if not ok:
        raise SystemExit(1)
