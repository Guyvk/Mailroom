#!/usr/bin/env bash
#
# The only supported way to run Mailroom while working on it.
#
#   scripts/dev.sh
#
# Three things, all of which have gone wrong at least once:
#
#   1. It owns the port. A server left running by an earlier session keeps
#      answering with the code it started with, while the one you just
#      started fails to bind and you debug the wrong process. Here the old
#      one is killed first, out loud.
#
#   2. It restarts itself when the endpoint's own code changes. serve.py is
#      a long-running process; it cannot pick up its own edits, which is
#      exactly the confusion this whole job exists to end.
#
#   3. It sets MAILROOM_DEV, which is what puts the reload poller in the
#      page and turns on /__dev/version. Editing build_app.py then reloads
#      the browser on its own — the page is generated, so its source is a
#      Python file like everything else here.
#
# The launchd job (which is how Mailroom normally runs, four times a day
# behind a fetch) holds the same port, so it is stopped for the duration
# and started again on the way out. That is the one thing this script does
# that outlives it if it is killed with -9; the line it prints says how to
# put it back.

set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${MAILROOM_PORT:-8765}"
LABEL="${MAILROOM_LABEL:-com.guyvankoolwijk.mailroom.serve}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="venv/bin/python"

export MAILROOM_DEV=1

if [ ! -x "$PY" ]; then
  echo "no $PY — see README.md for setup" >&2
  exit 1
fi

RESTORE_AGENT=""
SERVER=""
STAMP="$(mktemp -t mailroom-dev)"

cleanup() {
  if [ -n "$SERVER" ]; then
    kill "$SERVER" 2>/dev/null || true
    wait "$SERVER" 2>/dev/null || true
  fi
  rm -f "$STAMP"
  if [ -n "$RESTORE_AGENT" ]; then
    echo ""
    echo "» starting the background endpoint again"
    launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null \
      || echo "  could not: launchctl bootstrap gui/$(id -u) $PLIST"
  fi
}
trap cleanup EXIT INT TERM

# --- 1. take the port -------------------------------------------------------
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "» stopping the background endpoint ($LABEL)"
  echo "  it comes back when this exits; by hand:"
  echo "  launchctl bootstrap gui/$(id -u) $PLIST"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  RESTORE_AGENT="yes"
  sleep 1
fi

PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null || true)"
if [ -n "$PIDS" ]; then
  # shellcheck disable=SC2086
  echo "» port $PORT was held by pid(s) $(echo $PIDS | tr '\n' ' '), killing"
  # shellcheck disable=SC2086
  kill -9 $PIDS 2>/dev/null || true
  sleep 0.4
fi

# --- 2. run it, and again whenever its own code changes ---------------------
# Only the endpoint's code restarts the process. build_app.py is the page's
# source: changing it needs no restart, because the next request rebuilds
# the page and the poller in the browser has already asked for it.
WATCH=(serve.py mailroom)

start_server() {
  touch "$STAMP"
  "$PY" serve.py --port "$PORT" &
  SERVER=$!
}

echo "» http://127.0.0.1:$PORT   (dev mode: the page reloads itself)"
start_server

while true; do
  sleep 1
  if ! kill -0 "$SERVER" 2>/dev/null; then
    echo "» the server exited" >&2
    wait "$SERVER" 2>/dev/null || true
    exit 1
  fi
  if [ -n "$(find "${WATCH[@]}" -name '*.py' -newer "$STAMP" -print -quit 2>/dev/null)" ]; then
    echo "» endpoint code changed, restarting"
    kill "$SERVER" 2>/dev/null || true
    wait "$SERVER" 2>/dev/null || true
    start_server
  fi
done
