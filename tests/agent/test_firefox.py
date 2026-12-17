"""Firefox browser tabs: the Firefox host manifest and the Firefox message path.
Run with the agent venv: python -m pytest tests/agent"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from test_native_host import (
    T0,
    browser_events,
    msg,
    raw_rows,
    stdio,
)

from monitor_agent.ingest import host_manifest as hm
from monitor_agent.ingest import native_host as nh

ROOT = Path(__file__).resolve().parents[2]
FIREFOX_EXT = ROOT / "extension" / "firefox"
LAUNCHER = r"C:\Users\me\AppData\Local\Monitor\native-host\monitor_native_host.cmd"


def gecko_id() -> str:
    manifest = json.loads((FIREFOX_EXT / "manifest.json").read_text(encoding="utf-8"))
    return manifest["browser_specific_settings"]["gecko"]["id"]


# ---------- host manifest (required) ----------


def test_firefox_host_manifest_uses_allowed_extensions_and_gecko_id(tmp_path):
    out = tmp_path / "com.monitor.agent.firefox.json"
    hm.main(["firefox", "--launcher", LAUNCHER, "--out", str(out)])
    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")  # no BOM: Firefox would reject it
    manifest = json.loads(raw)
    assert manifest == {
        "name": "com.monitor.agent",
        "description": hm.DESCRIPTION,
        "path": LAUNCHER,
        "type": "stdio",
        "allowed_extensions": [gecko_id()],
    }
    assert "allowed_origins" not in manifest  # that key is Chromium's


def test_bundled_gecko_id_matches_the_default():
    assert gecko_id() == hm.FIREFOX_EXTENSION_ID
    assert gecko_id() in hm.firefox_manifest(LAUNCHER)["allowed_extensions"]


def test_chromium_manifest_is_unchanged_in_shape():
    manifest = hm.chromium_manifest(LAUNCHER, ["A" * 32, "a" * 32, "b" * 32])
    assert manifest["allowed_origins"] == [
        "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/",
        "chrome-extension://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/",
    ]
    assert "allowed_extensions" not in manifest


@pytest.mark.parametrize(
    "bad", ["not-an-id", "chrome-extension://x/", "a@b c", "{1234}"]
)
def test_bad_gecko_ids_are_refused(bad):
    with pytest.raises(hm.ManifestError):
        hm.firefox_manifest(LAUNCHER, [bad])


def test_guid_style_gecko_id_is_accepted():
    gid = "{3c2b4b9e-1d1f-4e7a-9a43-0c5d1b6f8e21}"
    assert hm.firefox_manifest(LAUNCHER, [gid])["allowed_extensions"] == [gid]


def test_bad_chromium_id_exits_with_a_message(tmp_path):
    with pytest.raises(SystemExit, match="not a Chromium extension id"):
        hm.main(
            [
                "chromium",
                "--launcher",
                LAUNCHER,
                "--out",
                str(tmp_path / "x.json"),
                "--id",
                "nope",
            ]
        )


# ---------- the extension itself ----------


def test_firefox_extension_blocks_private_windows_and_uses_browser_api():
    manifest = json.loads((FIREFOX_EXT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["incognito"] == "not_allowed"
    assert set(manifest["permissions"]) == {"tabs", "nativeMessaging"}
    assert manifest["background"]["persistent"] is True  # keeps the native port open
    script = (FIREFOX_EXT / "background.js").read_text(encoding="utf-8")
    assert "browser.runtime.connectNative" in script
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("//")
    )
    assert "chrome." not in code  # no Chromium-only API calls
    assert 'const BROWSER = "firefox"' in script
    assert 'const HOST = "com.monitor.agent"' in script


# ---------- Firefox tab event through the same host (required) ----------


def ff(url, title="Page", at=T0):
    return {**msg(url, title, at), "browser": "firefox"}


def test_firefox_tab_event_redacts_a_token_url(rig, db):
    tracker, clock, _, _ = rig
    secret = "https://accounts.example.com/cb?access_token=ff-S3CRET-tok&state=xyz#id_token=abc"
    clock.now = T0 + timedelta(seconds=7)
    # browser=None: the host works out the browser itself. Under pytest no
    # firefox.exe is a parent, so it falls back to what the extension reported.
    nh.serve(stdio(ff(secret, "Signed in", T0), ff(None, None, clock.now)), tracker)
    [event] = browser_events(db)
    assert event["source"] == "browser"
    assert event["app_name"] == "firefox"
    assert event["extra"] == {
        "domain": "accounts.example.com",
        "url": "https://accounts.example.com/cb",
    }
    assert event["duration_sec"] == 7 and event["owner"] == "alice"
    stored = raw_rows(db)
    for leaked in ("S3CRET", "access_token", "state=xyz", "id_token", "abc"):
        assert leaked not in stored


def test_firefox_process_is_detected_from_the_process_tree(monkeypatch):
    class Proc:
        def __init__(self, name, parent=None):
            self._name, self._parent = name, parent

        def name(self):
            return self._name

        def parent(self):
            return self._parent

    # firefox.exe -> cmd.exe (the .cmd launcher) -> venv python.exe -> host
    chain = Proc("python.exe", Proc("cmd.exe", Proc("firefox.exe")))
    monkeypatch.setattr(nh.psutil, "Process", lambda _pid: chain)
    assert nh.detect_browser("chrome") == "firefox"  # the process tree wins


def test_caller_is_logged_for_both_browser_families():
    assert nh.caller(["chrome-extension://abc/", "--parent-window=0"]) == (
        "chrome-extension://abc/"
    )
    assert nh.caller([r"C:\x\com.monitor.agent.firefox.json", gecko_id()]) == gecko_id()
    assert nh.caller([]) == "?"
