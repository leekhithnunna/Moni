#!/usr/bin/env bash
# Build the Linux agent: one self-contained file -> monitor-agent-<ver>-linux-<arch>.tar.gz
#
# Runs on Linux only (PyInstaller doesn't cross-compile). The binary works on
# distributions with the same or a newer glibc than the build machine, so build
# on the oldest distribution you want to support. Needs Python 3.11+ with Tk
# (Debian/Ubuntu: sudo apt install python3-venv python3-tk).
#
#   ./packaging/build_linux.sh             # from agent/
#   ./packaging/build_linux.sh --dry-run   # check + print the steps, build nothing
set -euo pipefail

DRY_RUN=0
OUT_DIR="${MONITOR_BUILD_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/monitor-build}"
VENV="${MONITOR_BUILD_VENV:-$HOME/.local/share/monitor/venvs/build}"
PYTHON="${PYTHON:-python3}"
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

PACKAGING="$(cd "$(dirname "$0")" && pwd)"
AGENT="$(dirname "$PACKAGING")"
REPO="$(dirname "$AGENT")"
DIST="$OUT_DIR/dist"
WORK="$OUT_DIR/work"
BIN="$DIST/monitor-agent"

step() {  # step "description" command...
  echo "==> $1"; shift
  if [ "$DRY_RUN" = 1 ]; then echo "    (dry run) $*"; else "$@"; fi
}

cd "$AGENT"
CHECK_PY="$PYTHON"; [ -x "$VENV/bin/python" ] && CHECK_PY="$VENV/bin/python"
echo "==> Check the spec and installer files"
"$CHECK_PY" "$PACKAGING/check_build.py" --platform linux --no-imports || [ "$DRY_RUN" = 1 ]
VERSION="$("$CHECK_PY" -c "import sys; sys.path.insert(0, '$PACKAGING'); import build_config; print(build_config.version())")"
ARCH="$(uname -m)"
NAME="monitor-agent-$VERSION-linux-$ARCH"
TARBALL="$OUT_DIR/$NAME.tar.gz"

if [ "$DRY_RUN" = 0 ] && [ "$(uname -s)" != "Linux" ]; then
  echo "build_linux.sh must run on Linux." >&2; exit 1
fi
[ -x "$VENV/bin/python" ] || step "Create the build venv $VENV" "$PYTHON" -m venv "$VENV"
step "Install build requirements" "$VENV/bin/python" -m pip install -q -r requirements-build.txt
step "Re-check with the build venv (imports)" "$VENV/bin/python" "$PACKAGING/check_build.py" --platform linux
step "pyinstaller -> $BIN" "$VENV/bin/python" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath "$DIST" --workpath "$WORK" "$PACKAGING/monitor_agent.spec"

smoke() {
  local help
  help="$("$BIN" --help)"
  for cmd in run setup configure login status register service native-host; do
    grep -Eq "^  $cmd " <<<"$help" || { echo "--help does not list $cmd" >&2; return 1; }
  done
  "$BIN" --version
}
step "Smoke test: --help lists every command" smoke

make_tarball() {
  local stage="$WORK/tar/$NAME"
  rm -rf "$WORK/tar"; mkdir -p "$stage"
  install -m 755 "$BIN" "$stage/monitor-agent"
  install -m 755 "$PACKAGING/linux/install.sh" "$stage/install.sh"
  install -m 644 "$PACKAGING/linux/INSTALL.txt" "$stage/INSTALL.txt"
  cp -R "$REPO/extension" "$stage/extension"
  tar -C "$WORK/tar" -czf "$TARBALL" "$NAME"
}
step "Tarball -> $TARBALL" make_tarball
echo
echo "Done. Give friends: $TARBALL"
