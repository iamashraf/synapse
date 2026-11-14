#!/bin/sh
# Machine-wide limit on concurrent test runs: usage `scripts/test_slot.sh <command...>`.
# TEST_SLOTS (default 3) slot files under TEST_SLOT_DIR (default /tmp/synapse-test-slots), each flock'd.
# The lock lives on the open file, so the kernel frees the slot when the command exits or is killed.
# python3 is used because macOS ships no flock(1).
exec python3 -I - "$@" <<'PY'
import fcntl, os, sys, time
d = os.environ.get("TEST_SLOT_DIR", "/tmp/synapse-test-slots")
n = int(os.environ.get("TEST_SLOTS", "3"))
os.makedirs(d, exist_ok=True)
t0 = time.monotonic()
while True:
    for i in range(n):
        fd = os.open(f"{d}/slot{i}", os.O_CREAT | os.O_RDWR, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            continue
        os.set_inheritable(fd, True)  # the command inherits the locked fd, so the slot is held until it ends
        print(f"test_slot: got slot {i} after waiting {time.monotonic() - t0:.0f}s", file=sys.stderr, flush=True)
        os.execvp(sys.argv[1], sys.argv[1:])
    time.sleep(1)
PY
