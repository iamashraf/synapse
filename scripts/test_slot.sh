#!/bin/sh
# Machine-wide limit on concurrent test runs: usage `scripts/test_slot.sh <command...>`.
# TEST_SLOTS (default 3, integer >= 1) slot files under TEST_SLOT_DIR (default /tmp/synapse-test-slots-<uid>), each flock'd.
# The lock lives on an open fd the command inherits, so the kernel frees the slot when the command and
# every process it left running have exited or been killed (a background server a test leaves behind holds the slot).
# The program goes in with -c, so the command's stdin stays the caller's. python3 is used because macOS ships no flock(1).
PROG=$(cat <<'PY'
import fcntl, os, sys, time
try:
    n = int(os.environ.get("TEST_SLOTS", "3"))
    assert n >= 1
except (ValueError, AssertionError):
    sys.exit("test_slot: TEST_SLOTS must be an integer >= 1")
d = os.environ.get("TEST_SLOT_DIR", f"/tmp/synapse-test-slots-{os.getuid()}")
os.makedirs(d, mode=0o700, exist_ok=True)
t0 = time.monotonic()
try:
    while True:
        for i in range(n):
            fd = os.open(f"{d}/slot{i}", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                continue
            os.set_inheritable(fd, True)
            print(f"test_slot: got slot {i} after waiting {time.monotonic() - t0:.0f}s", file=sys.stderr, flush=True)
            try:
                os.execvp(sys.argv[1], sys.argv[1:])
            except FileNotFoundError:
                print(f"test_slot: {sys.argv[1]}: command not found", file=sys.stderr)
                os._exit(127)
            except PermissionError:
                print(f"test_slot: {sys.argv[1]}: permission denied", file=sys.stderr)
                os._exit(126)
        time.sleep(1)
except KeyboardInterrupt:
    os._exit(130)
PY
)
[ $# -gt 0 ] || { echo "usage: test_slot.sh <command...>" >&2; exit 2; }
exec python3 -I -c "$PROG" "$@"
