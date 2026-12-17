"""Shared agent-test fixtures."""

import pytest
from test_native_host import db, rig  # noqa: F401  (shared with test_firefox.py)


@pytest.fixture(autouse=True)
def _no_real_windows(monkeypatch):
    """No test may open a real tray icon, dialog or collector process: a test
    that reaches one by accident fails instead of popping up on the desktop."""
    from monitor_agent import gui, tray

    def refuse(*_a, **_k):
        raise AssertionError("test tried to open a real tray / dialog")

    monkeypatch.setattr(tray, "_run_tray", refuse)
    for name in ("ask_consent", "ask_login", "ask_server"):
        if hasattr(gui, name):
            monkeypatch.setattr(gui, name, refuse)
