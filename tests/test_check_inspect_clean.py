"""scripts/check_inspect_clean.sh against a fake podman: names and PASS/FAIL only, never a value."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUMMY = "dummy-value-9q8w"

# a fake podman: `ps` lists two containers; `inspect` answers each template from fixed data, the way podman would render it
FAKE = r'''#!/bin/sh
case "$1" in
  ps) printf 'synapse-clean-1\nsynapse-dirty-1\n' ;;
  inspect)
    fmt="$3"; c="$4"
    case "$fmt" in
      *println*) if [ "$c" = synapse-dirty-1 ]; then printf 'PATH=/bin\nDATABASE_URL=postgresql://u:@DUMMY@@db/x\nREDIS_URL=redis://:@DUMMY@@h:6379\n'; else echo PATH=/bin; fi ;;
      *split*) if [ "$c" = synapse-dirty-1 ]; then echo "PATH LIVEKIT_API_SECRET LIVEKIT_API_KEY "; else echo "PATH LIVEKIT_API_SECRET_FILE CALL_TOKEN_TTL "; fi ;;
      *) if [ "$c" = synapse-dirty-1 ]; then echo "redis-server --requirepass @DUMMY@"; else echo "python -m synapse.callstate"; fi ;;
    esac ;;
esac
'''


def test_names_only_pass_and_fail(tmp_path):
    (tmp_path / "podman").write_text(FAKE.replace("@DUMMY@", DUMMY))
    (tmp_path / "podman").chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "PYTHON": sys.executable}
    r = subprocess.run(["sh", str(ROOT / "scripts/check_inspect_clean.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 1, r.stderr
    assert "PASS synapse-clean-1" in r.stdout
    assert "FAIL synapse-dirty-1: LIVEKIT_API_SECRET DATABASE_URL REDIS_URL (url with a password) (command carries a password)" in r.stdout
    assert DUMMY not in r.stdout + r.stderr and "inspect clean: FAIL" in r.stdout
