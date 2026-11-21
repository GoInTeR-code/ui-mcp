#!/bin/sh
# Linux launcher: resolve the live AT-SPI bus address before starting MCP.
# The bus is numbered per login session (bus_0, bus_1, ...), so ask D-Bus.
: "${XDG_RUNTIME_DIR:=/run/user/$(id -u)}"; export XDG_RUNTIME_DIR
: "${DBUS_SESSION_BUS_ADDRESS:=unix:path=$XDG_RUNTIME_DIR/bus}"; export DBUS_SESSION_BUS_ADDRESS
: "${DISPLAY:=:0}"; export DISPLAY

if [ -z "${AT_SPI_BUS_ADDRESS:-}" ]; then
  AT_SPI_BUS_ADDRESS=$(dbus-send --session --print-reply \
    --dest=org.a11y.Bus /org/a11y/bus org.a11y.Bus.GetAddress 2>/dev/null \
    | sed -n 's/^[[:space:]]*string "\(.*\)"[[:space:]]*$/\1/p')
fi
if [ -z "${AT_SPI_BUS_ADDRESS:-}" ]; then
  for sock in "$XDG_RUNTIME_DIR"/at-spi/bus_*; do
    [ -S "$sock" ] && AT_SPI_BUS_ADDRESS="unix:path=$sock" && break
  done
fi
export AT_SPI_BUS_ADDRESS

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -x "$DIR/.venv/bin/python" ]; then
  PYTHON="$DIR/.venv/bin/python"
else
  # No local venv: fall back to any Python available on PATH.
  PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)
fi
if [ -z "$PYTHON" ]; then
  echo "Python 3 not found. Create the local .venv or add python3 to PATH." >&2
  exit 1
fi
exec "$PYTHON" "$DIR/run.py" "$@"
