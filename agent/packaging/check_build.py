"""Check that a build can work before running PyInstaller (and in the tests).

    python packaging/check_build.py                  # this OS
    python packaging/check_build.py --platform darwin

Structure checks run for any target OS; "can this Python import the bundle's
modules" runs only for the OS you're on (macOS modules don't exist on Windows).
Exit code 1 lists the problems.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_config as bc

REPO = bc.AGENT.parent


def extension_id_from_key(key_b64: str) -> str:
    """Chromium's id for an extension with this public key."""
    digest = hashlib.sha256(base64.b64decode(key_b64)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _constant(path: Path, name: str) -> str | None:
    match = re.search(
        rf'^{name} = "([^"]+)"', path.read_text(encoding="utf-8"), re.MULTILINE
    )
    return match.group(1) if match else None


def check(platform: str, *, imports: bool | None = None) -> list[str]:
    family = bc.os_family(platform)
    problems: list[str] = []

    for path in (bc.SPEC, bc.ENTRY, bc.AGENT / "requirements-build.txt"):
        if not path.is_file():
            problems.append(f"missing {path.relative_to(bc.AGENT)}")
    if bc.SPEC.is_file():
        try:
            ast.parse(bc.SPEC.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            problems.append(f"spec does not parse: {exc}")
    for rel in [bc.BUILD_SCRIPTS[family], *bc.INSTALLER_FILES[family]]:
        if not (bc.PACKAGING / rel).is_file():
            problems.append(f"missing packaging/{rel}")

    for icon in (bc.ICON_PNG, bc.ICON_ICO):
        if not icon.is_file():
            problems.append(f"missing icon src/monitor_agent/assets/{icon.name}")
    spec_src = bc.SPEC.read_text(encoding="utf-8") if bc.SPEC.is_file() else ""
    if "datas=bc.DATAS" not in spec_src:
        problems.append("spec does not bundle bc.DATAS (tray icon)")
    reqs = (bc.AGENT / "requirements.txt").read_text(encoding="utf-8").lower()
    for dep in ("pystray", "pillow"):
        if dep not in reqs:
            problems.append(f"requirements.txt does not list {dep}")
    if family == "darwin" and "pyobjc-framework-usernotifications" not in reqs:
        problems.append("requirements.txt lacks pyobjc-framework-UserNotifications")

    build_reqs = bc.AGENT / "requirements-build.txt"
    if build_reqs.is_file() and "pyinstaller" not in build_reqs.read_text().lower():
        problems.append("requirements-build.txt does not list pyinstaller")

    version = bc.version()
    pyproject = (bc.AGENT / "pyproject.toml").read_text(encoding="utf-8")
    if f'version = "{version}"' not in pyproject:
        problems.append(f"pyproject.toml version differs from __version__ {version}")
    if family == "win32":
        iss = (bc.PACKAGING / "windows" / "monitor-agent.iss").read_text(
            encoding="utf-8"
        )
        for needle in (bc.NAME + ".exe", bc.WINDOWLESS_NAME + ".exe", "setup"):
            if needle not in iss:
                problems.append(f"monitor-agent.iss does not mention {needle}")

    # The CLI must offer every command the installers call.
    main_src = (bc.AGENT / "src" / "monitor_agent" / "__main__.py").read_text(
        encoding="utf-8"
    )
    for command in ("run", "setup", "configure", "register", "service", "native-host"):
        if f'"{command}": Command(' not in main_src:
            problems.append(f"__main__.py has no `{command}` command")

    # Fixed extension ids: what installers register must match the extensions.
    manifest = json.loads(
        (REPO / "extension" / "chromium" / "manifest.json").read_text("utf-8")
    )
    host_manifest = bc.AGENT / "src" / "monitor_agent" / "ingest" / "host_manifest.py"
    expected = _constant(host_manifest, "CHROMIUM_EXTENSION_ID")
    if "key" not in manifest:
        problems.append("extension/chromium/manifest.json has no fixed key")
    elif extension_id_from_key(manifest["key"]) != expected:
        problems.append("CHROMIUM_EXTENSION_ID does not match the extension's key")

    check_imports = (
        (bc.os_family(sys.platform) == family) if imports is None else imports
    )
    if check_imports:
        for module in bc.hidden_imports(platform):
            if importlib.util.find_spec(module.split(".")[0]) is None:
                problems.append(f"cannot import {module} (install requirements first)")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", default=sys.platform)
    parser.add_argument(
        "--no-imports",
        action="store_true",
        help="structure only (before the build venv exists)",
    )
    args = parser.parse_args(argv)
    problems = check(args.platform, imports=False if args.no_imports else None)
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if not problems:
        print(
            f"Build check OK for {bc.os_family(args.platform)} (version {bc.version()})."
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
