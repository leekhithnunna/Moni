#!/usr/bin/env bash
# Install the Monitor agent for the current Linux user (no root needed).
#
#   ./install.sh                                    # asks for the server address
#   ./install.sh --server-url https://monitor.example.com
#   ./install.sh --server-url https://192.168.1.20:8443 --ca-file ./ca.pem
#   ./install.sh --uninstall                        # keep your data
#   ./install.sh --uninstall --remove-data          # withdraw consent + delete data
#
# Copies the program to ~/.local/lib/monitor-agent (link in ~/.local/bin), then
# runs `monitor-agent setup`: server address, browser host for every installed
# browser, systemd user service running the tray app. The tray then shows the consent notice and
# the login window; nothing is recorded before you accept and log in.
set -euo pipefail

PREFIX="${MONITOR_PREFIX:-$HOME/.local/lib/monitor-agent}"
LINK="$HOME/.local/bin/monitor-agent"
EXE="$PREFIX/monitor-agent"
DATA="${XDG_CONFIG_HOME:-$HOME/.config}/monitor"
HERE="$(cd "$(dirname "$0")" && pwd)"

UNINSTALL=0; REMOVE_DATA=0; SETUP_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --server-url) SETUP_ARGS+=(--server-url "$2"); shift ;;
    --ca-file) SETUP_ARGS+=(--ca-file "$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"); shift ;;
    --uninstall) UNINSTALL=1 ;;
    --remove-data) REMOVE_DATA=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$UNINSTALL" = 1 ]; then
  if [ -x "$EXE" ]; then
    "$EXE" service uninstall || true
    "$EXE" register --uninstall || true
    [ "$REMOVE_DATA" = 1 ] && { "$EXE" consent --withdraw || true; }
  fi
  rm -rf "$PREFIX"; rm -f "$LINK"
  if [ "$REMOVE_DATA" = 1 ]; then
    rm -rf "$DATA/.env" "$DATA/ca.pem" "$DATA/data"
    echo "Removed the program and its data."
  else
    echo "Removed the program. Your settings and data stay in $DATA."
  fi
  exit 0
fi

[ -f "$HERE/monitor-agent" ] || { echo "monitor-agent not found next to install.sh; extract the whole tarball." >&2; exit 1; }
if [ -x "$EXE" ]; then
  echo "Stopping the running agent for the upgrade..."
  "$EXE" service stop >/dev/null 2>&1 || true
fi
mkdir -p "$PREFIX" "$(dirname "$LINK")"
install -m 755 "$HERE/monitor-agent" "$EXE"
ln -sf "$EXE" "$LINK"
echo "Installed $("$EXE" --version) to $PREFIX (command: monitor-agent)"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Note: add ~/.local/bin to PATH to type just 'monitor-agent'." ;; esac
if [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
  echo "Note: Wayland session: focus time and idle need an X11 (Xorg) session;"
  echo "      running apps and shell history are still recorded."
fi
exec "$EXE" setup ${SETUP_ARGS[@]+"${SETUP_ARGS[@]}"}
