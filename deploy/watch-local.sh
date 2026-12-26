#!/bin/sh
# Start a single local experiment and its reports. Reuse an existing collector.
set -eu
cd "$(dirname "$0")/.."
root="$PWD/artifacts/phase0/local-run"
mkdir -p "$root/live" "$root/comparison"
bin=${CARGO_TARGET_DIR:-"$PWD/ingest/target"}/debug
if [ ! -x "$bin/flip-capture" ]; then bin="$PWD/../skyblock-rust-target/debug"; fi
export FLIP_REPLAY_BIN="$bin/flip-replay"
test -x "$FLIP_REPLAY_BIN" && test -x "$bin/flip-capture" || { echo 'Build both Rust binaries first.' >&2; exit 1; }
py=${FLIP_PYTHON:-python3}
# Reports need only Python 3.10+ and the Rust replay executable.
"$py" -c 'import sys; assert sys.version_info >= (3,10)'
capture=
coverage=
compare=
stop() {
  for pid in "$capture" "$coverage" "$compare"; do
    if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || :; fi
  done
  exit 0
}
trap stop INT TERM HUP
locked() {
  "$py" - "$1" <<'PY'
import fcntl,sys
with open(sys.argv[1],"a") as f:
    try:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
sys.exit(1)
PY
}
if locked "$root/comparison/.lock" && locked "$root/live/.collector.lock"; then
  echo "The local comparison and capture are already running."
  exit 0
fi
if ! locked "$root/live/.collector.lock"; then
  deploy/run-local.sh "$bin/flip-capture" "$root/live" >> "$root/capture.log" 2>&1 &
  capture=$!
fi
if ! locked "$root/comparison/.lock"; then
  "$py" -m scripts.coverage_48h "$root/live" "$root" --watch >> "$root/coverage.log" 2>&1 &
  coverage=$!
  "$py" -m scripts.compare_48h --archive "$root/live" --output "$root/comparison" --watch >> "$root/compare.log" 2>&1 &
  compare=$!
fi
echo "Local archive $root/live. Keep this session open."
wait
