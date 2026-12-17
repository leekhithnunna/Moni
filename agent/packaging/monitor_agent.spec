# PyInstaller spec for the Monitor agent. Build with the per-OS script
# (build_windows.ps1 / build_macos.sh / build_linux.sh), not by hand.
# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

sys.path.insert(0, str(Path(SPECPATH)))  # noqa: F821  (SPECPATH is set by PyInstaller)
import build_config as bc  # noqa: E402

FAMILY = bc.os_family(sys.platform)
hidden = list(bc.hidden_imports(sys.platform))
for package in bc.COLLECT_SUBMODULES[FAMILY]:
    hidden += collect_submodules(package)

a = Analysis(  # noqa: F821
    [str(bc.ENTRY)],
    pathex=[str(bc.AGENT / "src")],
    hiddenimports=hidden,
    datas=bc.DATAS,
    excludes=bc.EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

if FAMILY == "linux":
    # One self-contained file.
    exe = EXE(  # noqa: F821
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        name=bc.NAME,
        console=True,
        strip=False,
        upx=False,
    )
elif FAMILY == "win32":
    # One folder, two programs over the same files: console + windowless.
    console_exe = EXE(  # noqa: F821
        pyz,
        a.scripts,
        exclude_binaries=True,
        name=bc.NAME,
        console=True,
        icon=str(bc.ICON_ICO),
        upx=False,
    )
    windowless_exe = EXE(  # noqa: F821
        pyz,
        a.scripts,
        exclude_binaries=True,
        name=bc.WINDOWLESS_NAME,
        console=False,
        icon=str(bc.ICON_ICO),
        upx=False,
    )
    coll = COLLECT(  # noqa: F821
        console_exe, windowless_exe, a.binaries, a.datas, name=bc.NAME, upx=False
    )
else:  # darwin
    exe = EXE(  # noqa: F821
        pyz,
        a.scripts,
        exclude_binaries=True,
        name=bc.NAME,
        console=False,
        argv_emulation=False,
        upx=False,
    )
    coll = COLLECT(exe, a.binaries, a.datas, name=bc.NAME, upx=False)  # noqa: F821
    app = BUNDLE(  # noqa: F821
        coll,
        name=f"{bc.APP_NAME}.app",
        icon=str(bc.ICON_PNG),  # PyInstaller converts it to .icns (needs Pillow)
        bundle_identifier=bc.BUNDLE_ID,
        version=bc.version(),
        info_plist={
            "CFBundleDisplayName": bc.APP_NAME,
            "CFBundleShortVersionString": bc.version(),
            "LSUIElement": True,  # background agent: no Dock icon
            "LSMinimumSystemVersion": "11.0",
            "NSHumanReadableCopyright": "Consent-based activity logger",
        },
    )
