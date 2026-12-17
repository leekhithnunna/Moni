"""Native-messaging host manifests, one per browser family.

Chromium (Chrome, Edge, Brave) and Firefox read the same kind of JSON file but
name the allowed callers differently:

    Chromium:  "allowed_origins":    ["chrome-extension://<32 letters a-p>/"]
    Firefox:   "allowed_extensions": ["<gecko id from extension/firefox/manifest.json>"]

scripts/register_native_host.ps1 calls this module to write the files, then
points each browser's registry key at them:

    python -m monitor_agent.ingest.host_manifest chromium --launcher L --out F --id ID [--id ...]
    python -m monitor_agent.ingest.host_manifest firefox  --launcher L --out F [--id GECKO_ID]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from monitor_agent.ingest.native_host import HOST_NAME

# Must equal browser_specific_settings.gecko.id in extension/firefox/manifest.json
# (a test checks this). A fixed id is what lets the host manifest allow it.
FIREFOX_EXTENSION_ID = "tab-activity@monitor-agent.local"
# Fixed by the public "key" in extension/chromium/manifest.json (sha256 of the key,
# first 32 hex digits mapped 0-f -> a-p; a test checks this). Same id on every
# machine, so installers can register Chrome/Edge/Brave without asking for it.
CHROMIUM_EXTENSION_ID = "ehgecooddbpifehofiaefhjamkhhjaap"
DESCRIPTION = "Monitor agent: browser tab activity"

_CHROMIUM_ID = re.compile(r"^[a-p]{32}$")
# Firefox add-on ids: email-like, or a {GUID}.
_GECKO_ID = re.compile(
    r"^(\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}"
    r"|[A-Za-z0-9._+-]*@[A-Za-z0-9._-]+)$"
)


class ManifestError(ValueError):
    pass


def _base(launcher: str) -> dict[str, Any]:
    return {
        "name": HOST_NAME,
        "description": DESCRIPTION,
        "path": launcher,
        "type": "stdio",
    }


def chromium_manifest(launcher: str, extension_ids: list[str]) -> dict[str, Any]:
    ids = list(dict.fromkeys(i.strip().lower() for i in extension_ids if i.strip()))
    if not ids:
        raise ManifestError("At least one Chromium extension id is needed.")
    for i in ids:
        if not _CHROMIUM_ID.match(i):
            raise ManifestError(
                f"'{i}' is not a Chromium extension id (32 letters a-p)."
            )
    return {
        **_base(launcher),
        "allowed_origins": [f"chrome-extension://{i}/" for i in ids],
    }


def firefox_manifest(
    launcher: str, gecko_ids: list[str] | None = None
) -> dict[str, Any]:
    ids = list(dict.fromkeys(i.strip() for i in (gecko_ids or []) if i.strip()))
    ids = ids or [FIREFOX_EXTENSION_ID]
    for i in ids:
        if not _GECKO_ID.match(i):
            raise ManifestError(
                f"'{i}' is not a Firefox add-on id (name@domain or {{GUID}})."
            )
    return {**_base(launcher), "allowed_extensions": ids}


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    """UTF-8 without a BOM: browsers reject a manifest that starts with one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m monitor_agent.ingest.host_manifest"
    )
    parser.add_argument("kind", choices=["chromium", "firefox"])
    parser.add_argument("--launcher", required=True, help="path of the host launcher")
    parser.add_argument(
        "--out", required=True, type=Path, help="manifest file to write"
    )
    parser.add_argument(
        "--id",
        action="append",
        default=[],
        help="allowed extension id (repeatable); Firefox defaults to the bundled id",
    )
    args = parser.parse_args(argv)
    try:
        if args.kind == "chromium":
            manifest = chromium_manifest(args.launcher, args.id)
        else:
            manifest = firefox_manifest(args.launcher, args.id)
    except ManifestError as exc:
        raise SystemExit(f"Error: {exc}") from None
    write_manifest(args.out, manifest)


if __name__ == "__main__":
    main()
