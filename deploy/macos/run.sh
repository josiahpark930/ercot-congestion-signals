#!/bin/zsh
# launchd entry point: one ercot-signal command, serialised with any other run, logged under data/logs.
set -u
APP="/path/to/ercot-congestion-signals"
cd "$APP" || exit 1
mkdir -p data/logs
/usr/bin/lockf -t 900 /tmp/ercot-signal.lock "$APP/.venv/bin/ercot-signal" "$@" >> data/logs/launchd.log 2>&1
