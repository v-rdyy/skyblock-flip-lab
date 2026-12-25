#!/bin/sh
# Session-scoped supervision for a laptop. Linux uses the service unit directly.
set -eu
bin=${1:-ingest/target/debug/flip-capture}
archive=${2:-artifacts/flip-lab/live}
mkdir -p "$archive"
test -x "$bin" || { echo "Build flip-capture first" >&2; exit 1; }
child=
stop() {
  if [ -n "$child" ]; then kill "$child" 2>/dev/null || :; fi
  exit 0
}
trap stop TERM INT HUP
echo $$ > "$archive/supervisor.pid"
trap 'rm -f "$archive/supervisor.pid"' EXIT
while :; do
  "$bin" "$archive" --continuous 60 &
  child=$!
  wait "$child" || echo "Collector exited at $(date -u). Restarting in 15 seconds." >&2
  child=
  sleep 15
done
