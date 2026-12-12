"""scripts/restart_langfuse.sh against a fake podman that logs: order, the Postgres reload, the bounded health wait, the notice file.
Nothing here touches a real container."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "restart_langfuse.sh"

FAKE = """#!/bin/sh
echo "$*" >> "$CALLS"
case "$1" in
  inspect) case "$*" in *"$UNHEALTHY"*) echo "unhealthy|true" ;; *) echo "healthy|true" ;; esac ;;
  container) exit 1 ;;
esac
exit 0
"""


def run(tmp_path, unhealthy="none-such"):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "podman").write_text(FAKE)
    (bin_ / "podman").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "CALLS": str(tmp_path / "calls"), "UNHEALTHY": unhealthy,
           "LANGFUSE_HEALTH_WAIT": "1", "LANGFUSE_RESTART_NOTICE": str(tmp_path / "notice.log")}
    r = subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    notice = (tmp_path / "notice.log").read_text().splitlines() if (tmp_path / "notice.log").exists() else []
    return r, [c for c in calls if c.split()[0] in ("restart", "kill")], notice


def test_stores_restart_and_are_waited_on_then_postgres_reloads_then_the_clients_restart(tmp_path):
    r, calls, notice = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert calls == ["restart synapse-langfuse-redis-1", "restart synapse-langfuse-clickhouse-1", "restart synapse-langfuse-minio-1",
                     "kill --signal HUP synapse-langfuse-postgres-1", "restart synapse-langfuse-web-1", "restart synapse-langfuse-tls-1",
                     "restart synapse-langfuse-worker-1"]
    assert len(notice) == 9 and notice[-1].endswith("Langfuse certificate reload done")


def test_an_unhealthy_store_leaves_web_and_the_worker_running_and_says_so(tmp_path):
    r, calls, notice = run(tmp_path, unhealthy="langfuse-clickhouse")
    assert r.returncode == 1
    assert "restart synapse-langfuse-web-1" not in calls and "restart synapse-langfuse-worker-1" not in calls
    assert any("langfuse-clickhouse failed or it is not healthy" in n for n in notice)
    assert notice[-1].endswith("langfuse-worker were not restarted")
