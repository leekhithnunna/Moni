"""What the frozen agent is made of, per OS. Read by monitor_agent.spec,
check_build.py and the tests, so names and contents live in one place.

Layout per OS (artifacts are built on that OS; no cross-compiling):
- Windows: one folder (onedir) with two programs sharing the same files:
  monitor-agent.exe (console: CLI + browser native host, which needs stdin)
  and monitor-agentw.exe (no console window: Task Scheduler, double-click).
  Shipped as a zip + install.ps1 (and an Inno Setup installer when ISCC exists).
- macOS: "Monitor Agent.app" (LSUIElement: no Dock icon), in a .dmg.
- Linux: one self-contained file (onefile) in a tarball with install.sh.
"""

from __future__ import annotations

import re
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
AGENT = PACKAGING.parent
SPEC = PACKAGING / "monitor_agent.spec"
ENTRY = PACKAGING / "entry.py"
ASSETS = AGENT / "src" / "monitor_agent" / "assets"  # tray icon, bundled as data
ICON_PNG = ASSETS / "icon.png"
ICON_ICO = ASSETS / "icon.ico"  # Windows exe + setup.exe icon
# Data folders shipped inside the frozen app: (source dir, destination in bundle).
DATAS = [(str(ASSETS), "monitor_agent/assets")]

NAME = "monitor-agent"  # console program / CLI name
WINDOWLESS_NAME = "monitor-agentw"  # Windows: same program, no console window
APP_NAME = "Monitor Agent"  # macOS bundle + installer display name
BUNDLE_ID = "com.monitor.agent"

COMMON_HIDDEN = [
    "monitor_agent",  # submodules are collected; handlers import lazily
    "tkinter",
    "tkinter.ttk",
    "tkinter.filedialog",
    "tkinter.messagebox",
    # Tray (pystray picks its backend at runtime) + icon drawing.
    "pystray",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
]
PLATFORM_HIDDEN: dict[str, list[str]] = {
    "win32": [
        "win32api",
        "win32con",
        "win32event",
        "win32gui",
        "win32process",
        "pywintypes",
    ],
    "darwin": ["AppKit", "Quartz", "Foundation", "objc", "UserNotifications"],
    "linux": ["Xlib", "Xlib.display", "Xlib.ext.screensaver", "Xlib.error"],
}
# Packages whose submodules are loaded dynamically, so PyInstaller can't see them.
COLLECT_SUBMODULES: dict[str, list[str]] = {
    "win32": ["monitor_agent", "pystray"],
    "darwin": ["monitor_agent", "pystray"],
    "linux": ["monitor_agent", "pystray", "Xlib"],
}
EXCLUDES = ["pytest", "_pytest", "black", "ruff", "setuptools", "pip", "IPython"]

# Installer pieces that must exist for each OS (relative to packaging/).
INSTALLER_FILES: dict[str, list[str]] = {
    "win32": [
        "windows/install.ps1",
        "windows/install.cmd",
        "windows/monitor-agent.iss",
    ],
    "darwin": ["macos/INSTALL.txt"],
    "linux": ["linux/install.sh", "linux/INSTALL.txt"],
}
BUILD_SCRIPTS = {
    "win32": "build_windows.ps1",
    "darwin": "build_macos.sh",
    "linux": "build_linux.sh",
}


def os_family(platform: str) -> str:
    if platform.startswith("linux"):
        return "linux"
    if platform in ("win32", "darwin"):
        return platform
    raise ValueError(f"No build for {platform}")


def version() -> str:
    """monitor_agent.__version__, read without importing the package."""
    init = (AGENT / "src" / "monitor_agent" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__ = "([^"]+)"', init)
    if not match:
        raise ValueError("no __version__ in monitor_agent/__init__.py")
    return match.group(1)


def hidden_imports(platform: str) -> list[str]:
    return [*COMMON_HIDDEN, *PLATFORM_HIDDEN[os_family(platform)]]


def artifact_name(platform: str, arch: str) -> str:
    family = {"win32": "windows", "darwin": "macos", "linux": "linux"}[
        os_family(platform)
    ]
    return f"{NAME}-{version()}-{family}-{arch}"
