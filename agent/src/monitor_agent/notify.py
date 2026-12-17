"""Native OS notifications behind one call: notify(title, message) -> bool.

Backends (the first that works is used; nothing available = silently False):
- Windows: the tray icon's own notification (Shell_NotifyIcon, shown as a toast
  on Windows 10/11) when the tray is running; else a WinRT toast through
  Windows PowerShell 5.1, started hidden.
- macOS: UserNotifications (pyobjc) inside the .app bundle, which has the
  bundle id that framework needs; else `osascript -e 'display notification'`.
- Linux: `notify-send` (libnotify).

Notifications are a courtesy, never a requirement: every failure is logged at
debug level and swallowed, so a missing backend can't stop the agent.
"""

from __future__ import annotations

import base64
import logging
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable
from typing import Any
from xml.sax.saxutils import escape

log = logging.getLogger(__name__)

APP_NAME = "Monitor Agent"
# PowerShell's own AppUserModelID: toasts need a registered app id, and this one
# exists on every Windows 10/11 machine.
_POWERSHELL_AUMID = (
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
)
_CREATE_NO_WINDOW = 0x08000000

_tray_icon: Any = None  # a pystray.Icon while the tray runs

Popen = Callable[..., Any]
Which = Callable[[str], str | None]


def register_tray_icon(icon: Any) -> None:
    """The tray calls this so Windows notifications come from its icon."""
    global _tray_icon
    _tray_icon = icon


def notify(
    title: str,
    message: str,
    *,
    platform: str | None = None,
    which: Which = shutil.which,
    popen: Popen = subprocess.Popen,
) -> bool:
    """Show a notification. True if a backend accepted it; never raises."""
    platform = platform or sys.platform
    try:
        if platform == "win32":
            return _windows(title, message, which, popen)
        if platform == "darwin":
            return _macos(title, message, which, popen)
        if platform.startswith("linux"):
            return _linux(title, message, which, popen)
    # A notification must never crash the agent, whatever the backend raises.
    except Exception as exc:  # noqa: BLE001
        log.debug("Notification failed (%s): %s", platform, exc)
    return False


# ---------- Windows ----------


def windows_toast_script(title: str, message: str) -> str:
    xml = (
        "<toast><visual><binding template='ToastGeneric'>"
        f"<text>{escape(title)}</text><text>{escape(message)}</text>"
        "</binding></visual></toast>"
    ).replace("'", "''")
    return (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "ContentType = WindowsRuntime] | Out-Null\n"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$xml.LoadXml('{xml}')\n"
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml\n"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        f"'{_POWERSHELL_AUMID}').Show($toast)\n"
    )


def _windows(title: str, message: str, which: Which, popen: Popen) -> bool:
    icon = _tray_icon
    if icon is not None and getattr(icon, "HAS_NOTIFICATION", True):
        icon.notify(message, title)
        return True
    shell = which("powershell")  # WinRT types need Windows PowerShell 5.1, not pwsh
    if not shell:
        return False
    encoded = base64.b64encode(windows_toast_script(title, message).encode("utf-16-le"))
    popen(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            encoded.decode("ascii"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_CREATE_NO_WINDOW,
    )
    return True


# ---------- macOS ----------


def _in_app_bundle() -> bool:
    from Foundation import NSBundle  # pyobjc

    return bool(NSBundle.mainBundle().bundleIdentifier())


def _macos_user_notification(title: str, message: str) -> None:
    import UserNotifications as un  # pyobjc-framework-UserNotifications

    center = un.UNUserNotificationCenter.currentNotificationCenter()
    center.requestAuthorizationWithOptions_completionHandler_(
        un.UNAuthorizationOptionAlert | un.UNAuthorizationOptionSound,
        lambda granted, err: None,
    )
    content = un.UNMutableNotificationContent.alloc().init()
    content.setTitle_(title)
    content.setBody_(message)
    request = un.UNNotificationRequest.requestWithIdentifier_content_trigger_(
        str(uuid.uuid4()), content, None
    )
    center.addNotificationRequest_withCompletionHandler_(request, None)


def applescript_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _macos(title: str, message: str, which: Which, popen: Popen) -> bool:
    try:
        if _in_app_bundle():
            _macos_user_notification(title, message)
            return True
    except ImportError:
        pass
    osascript = which("osascript")
    if not osascript:
        return False
    script = (
        f"display notification {applescript_string(message)} "
        f"with title {applescript_string(title)}"
    )
    popen(
        [osascript, "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return True


# ---------- Linux ----------


def _linux(title: str, message: str, which: Which, popen: Popen) -> bool:
    command = which("notify-send")
    if not command:
        return False
    popen(
        [
            command,
            f"--app-name={APP_NAME}",
            "--icon=dialog-information",
            title,
            message,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True
