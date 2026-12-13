#!/usr/bin/env bash
# Rerun the race tests and the existing concurrency tests N times (default 20) under CPU-burner load.
# Stops at the first failure and prints the command that reproduces it. See docs/4-testing.md, "Race hunting".
#   scripts/race_check.sh [N]
# Env: RACE_ONLY=1 runs only tests/test_race_*.py; RACE_BURNERS=<count> CPU burners (default: one per core); RACE_PYTHON=<python> (default: .venv/bin/python).
set -u
cd "$(dirname "$0")/.."

runs=${1:-20}
py=${RACE_PYTHON:-.venv/bin/python}
burners=${RACE_BURNERS:-$( (sysctl -n hw.ncpu 2>/dev/null || nproc) | head -n1 )}

files=(
  tests/test_race_*.py
  tests/test_audit_chain_concurrency.py
  tests/test_seedfile.py
  tests/test_staff_escalation.py tests/test_staff_escalation_handled.py tests/test_staff_escalation_mine.py
  tests/test_console_sse_latency.py
  tests/test_tls_proxy.py
  tests/test_locks.py tests/test_flow_lock.py tests/test_guard_lock.py tests/test_guard_lock_handoff.py
  tests/test_callstate_store_threads.py tests/test_callstate_migrate_race.py
)

if [ -n "${RACE_ONLY:-}" ]; then files=(tests/test_race_*.py); fi  # the new race tests alone: about a tenth of the time

if "$py" -c "import pytest_randomly" 2>/dev/null; then shuffle=1; else shuffle=0; fi

pids=()
cleanup() { for p in "${pids[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null; done; }
trap cleanup EXIT INT TERM
for _ in $(seq "$burners"); do
  "$py" -c 'while True: pass' &
  pids+=("$!")
done
echo "race_check: $runs runs, $burners CPU burners, $([ $shuffle = 1 ] && echo 'pytest-randomly shuffle' || echo 'no shuffle (pytest-randomly not installed)')"

for i in $(seq "$runs"); do
  if [ $shuffle = 1 ]; then
    seed=$RANDOM$RANDOM
    order=(-p randomly "--randomly-seed=$seed")
  else
    seed=-
    order=(-p no:randomly)
  fi
  cmd=("$py" -m pytest "${files[@]}" -q -x -p no:cacheprovider "${order[@]}")
  echo "run $i/$runs seed=$seed"
  if ! "${cmd[@]}"; then
    echo "race_check: FAILED on run $i/$runs (seed $seed). Reproduce with:"
    echo "  ${cmd[*]}"
    exit 1
  fi
done
echo "race_check: $runs runs passed under $burners CPU burners"
