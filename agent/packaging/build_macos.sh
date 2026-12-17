#!/usr/bin/env bash
# Build the macOS agent: "Monitor Agent.app" -> monitor-agent-<ver>-macos-<arch>.dmg
#
# Runs on macOS only (PyInstaller doesn't cross-compile; build on Apple Silicon for
# arm64, on Intel for x86_64). Needs Python 3.11+ from python.org (includes Tk).
# Uses a separate build venv and builds outside Google Drive.
#
#   ./packaging/build_macos.sh             # from agent/
#   ./packaging/build_macos.sh --dry-run   # check + print the steps, build nothing
#
# The app is ad-hoc signed (codesign -s -), not notarized: friends see a Gatekeeper
# warning the first time (see packaging/macos/INSTALL.txt for "Open Anyway").
set -euo pipefail

DRY_RUN=0
OUT_DIR="${MONITOR_BUILD_DIR:-$HOME/Library/Caches/monitor-build}"
VENV="${MONITOR_BUILD_VENV:-$HOME/.local/share/monitor/venvs/build}"
PYTHON="${PYTHON:-python3}"
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

PACKAGING="$(cd "$(dirname "$0")" && pwd)"
AGENT="$(dirname "$PACKAGING")"
REPO="$(dirname "$AGENT")"
DIST="$OUT_DIR/dist"
WORK="$OUT_DIR/work"
APP="$DIST/Monitor Agent.app"
BIN="$APP/Contents/MacOS/monitor-agent"

step() {  # step "description" command...
  echo "==> $1"; shift
  if [ "$DRY_RUN" = 1 ]; then echo "    (dry run) $*"; else "$@"; fi
}

cd "$AGENT"
CHECK_PY="$PYTHON"; [ -x "$VENV/bin/python" ] && CHECK_PY="$VENV/bin/python"
echo "==> Check the spec and installer files"
"$CHECK_PY" "$PACKAGING/check_build.py" --platform darwin --no-imports || [ "$DRY_RUN" = 1 ]
VERSION="$("$CHECK_PY" -c "import sys; sys.path.insert(0, '$PACKAGING'); import build_config; print(build_config.version())")"
ARCH="$(uname -m)"
DMG="$OUT_DIR/monitor-agent-$VERSION-macos-$ARCH.dmg"

if [ "$DRY_RUN" = 0 ] && [ "$(uname -s)" != "Darwin" ]; then
  echo "build_macos.sh must run on macOS." >&2; exit 1
fi
[ -x "$VENV/bin/python" ] || step "Create the build venv $VENV" "$PYTHON" -m venv "$VENV"
step "Install build requirements" "$VENV/bin/python" -m pip install -q -r requirements-build.txt
step "Re-check with the build venv (imports)" "$VENV/bin/python" "$PACKAGING/check_build.py" --platform darwin
step "pyinstaller -> $APP" "$VENV/bin/python" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath "$DIST" --workpath "$WORK" "$PACKAGING/monitor_agent.spec"
step "Ad-hoc sign the app" codesign --force --deep --sign - "$APP"

smoke() {
  local help
  help="$("$BIN" --help)"
  for cmd in run setup configure login status register service native-host; do
    grep -Eq "^  $cmd " <<<"$help" || { echo "--help does not list $cmd" >&2; return 1; }
  done
  "$BIN" --version
}
step "Smoke test: --help lists every command" smoke

make_dmg() {
  local stage="$WORK/dmg"
  rm -rf "$stage"; mkdir -p "$stage"
  cp -R "$APP" "$stage/"
  ln -s /Applications "$stage/Applications"
  cp -R "$REPO/extension" "$stage/extension"
  cp "$PACKAGING/macos/INSTALL.txt" "$stage/INSTALL.txt"
  rm -f "$DMG"
  hdiutil create -volname "Monitor Agent" -srcfolder "$stage" -ov -format UDZO "$DMG" >/dev/null
}
step "Disk image -> $DMG" make_dmg
echo
echo "Done. Give friends: $DMG"
