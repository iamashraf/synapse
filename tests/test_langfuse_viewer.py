"""stack.sh seed_langfuse_viewer (VIEWER role, rerun-safe, no secret shown) and the console trace link (calls.watch + CONSOLE_TRACE_URL only)."""
import os
import subprocess
from pathlib import Path

from synapse.console.calls_api import trace_link

STACK = Path(__file__).resolve().parents[1] / "scripts" / "stack.sh"
PW, PGPW, HASH = "Viewer-pw-SECRET-1", "Pg-pw-SECRET-2", "$2b$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234"


def run(tmp_path, hash_out=HASH, psql_exit=0):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    (b / "podman").write_text(f"""#!/bin/sh
echo "ARGS $*" >> "{tmp_path}/log"
case "$*" in
  *node*) cat > /dev/null; printf '%s' '{hash_out}';;
  *psql*) cat >> "{tmp_path}/sql"; echo "PGENV=$PGPASSWORD" >> "{tmp_path}/log"; exit {psql_exit};;
esac
""")
    (b / "podman").chmod(0o755)
    (tmp_path / "langfuse").mkdir(exist_ok=True)
    (tmp_path / "langfuse/viewer_password").write_text(PW)
    (tmp_path / "langfuse/postgres_password").write_text(PGPW)
    text = STACK.read_text()
    body = text[text.index("seed_langfuse_viewer() {"):text.index("ready() {")]
    r = subprocess.run(["sh", "-c", f'SECRETS_DIR="{tmp_path}"\n{body}\nseed_langfuse_viewer'], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PATH": f"{b}:{os.environ['PATH']}"})
    return r, (tmp_path / "sql").read_text() if (tmp_path / "sql").exists() else ""


def test_viewer_is_org_viewer_upserted_and_no_secret_is_shown(tmp_path):
    r, sql = run(tmp_path)
    assert r.returncode == 0 and "viewer@synapse.local" in r.stdout
    assert "'VIEWER'" in sql and "ADMIN" not in sql and "OWNER" not in sql  # mutant: viewer gets admin
    assert sql.count("ON CONFLICT") == 2  # mutant: not rerun-safe
    assert HASH in sql and PW not in sql
    assert sql.splitlines()[0] == f"\\set h '{HASH}'" and sql.count(HASH) == 1 and ":'h'" in sql  # hash is a psql variable, not spliced into SQL
    shown = r.stdout + r.stderr + (tmp_path / "log").read_text().split("PGENV")[0]  # the password reaches psql by environment only, not argv
    assert PW not in shown and PGPW not in shown and HASH not in shown  # mutant: secret printed


def test_a_failed_hash_or_write_seeds_nothing_and_says_so(tmp_path):
    r, sql = run(tmp_path, hash_out="oops")
    assert "not seeded" in r.stderr and sql == ""
    for bad in (HASH[:-1] + "'", HASH[:-1] + ";", HASH + "x", "$2b$1x$" + HASH[7:]):  # shell/SQL metacharacters or wrong shape never reach psql
        (tmp_path / "sql").unlink(missing_ok=True)
        r, sql = run(tmp_path, hash_out=bad)
        assert "not seeded" in r.stderr and sql == ""
    r, _ = run(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, psql_exit=1)
    assert "not seeded" in r.stderr and "demo login" not in r.stdout


class U:  # authorize() is the real one; a supervisor can watch, a viewer-of-calls cannot
    pass


def test_trace_link_needs_base_url_id_and_watch(monkeypatch):
    from synapse.console import calls_api
    seen = []
    monkeypatch.setattr(calls_api, "authorize", lambda u, a, *x: seen.append(a) or type("D", (), {"allowed": u == "sup"})())
    t = "a" * 32
    assert trace_link("sup", t, "http://127.0.0.1:3000/") == f"http://127.0.0.1:3000/project/synapse/traces/{t}"
    assert trace_link("reader", t, "http://127.0.0.1:3000") is None  # mutant: link without calls.watch
    assert trace_link("sup", None, "http://x") is None and trace_link("sup", t, "") is None
    assert trace_link("sup", t, "javascript:alert(1)") is None
    assert set(seen) == {"calls.watch"}
