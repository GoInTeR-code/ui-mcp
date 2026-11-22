#!/bin/sh
# Linux launcher: resolve the LIVE AT-SPI bus address on every start.
# The bus is numbered per login session (bus_0, bus_1, ...), and a long-running
# MCP client may pass down an AT_SPI_BUS_ADDRESS inherited from an old session.
# Never trust the inherited value: ask D-Bus and verify the socket exists.
: "${XDG_RUNTIME_DIR:=/run/user/$(id -u)}"; export XDG_RUNTIME_DIR
: "${DBUS_SESSION_BUS_ADDRESS:=unix:path=$XDG_RUNTIME_DIR/bus}"; export DBUS_SESSION_BUS_ADDRESS
: "${DISPLAY:=:0}"; export DISPLAY

AT_SPI_BUS_ADDRESS=""
live=$(dbus-send --session --print-reply \
  --dest=org.a11y.Bus /org/a11y/bus org.a11y.Bus.GetAddress 2>/dev/null \
  | sed -n 's/^[[:space:]]*string "\(.*\)"[[:space:]]*$/\1/p')
if [ -n "$live" ]; then
  sock=${live#unix:path=}
  sock=${sock%%,*}
  if [ -S "$sock" ]; then
    AT_SPI_BUS_ADDRESS=$live
  fi
fi

# Fallback: newest live socket. Sockets left over from previous sessions can
# still be present, so picking the first glob match is not enough.
if [ -z "$AT_SPI_BUS_ADDRESS" ]; then
  best=""
  for sock in "$XDG_RUNTIME_DIR"/at-spi/bus_*; do
    [ -S "$sock" ] || continue
    if [ -z "$best" ] || [ "$sock" -nt "$best" ]; then
      best=$sock
    fi
  done
  if [ -n "$best" ]; then
    AT_SPI_BUS_ADDRESS="unix:path=$best"
  fi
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
