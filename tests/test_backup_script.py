"""scripts/backup.sh run for real against a repo copy in tmp_path, with podman replaced by a fake that maps each named volume to a
fixture folder and runs the snapshot on the host. Nothing here reaches a container, a volume or the shared podman machine."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.callstate.__main__ import own_audit_dir

ROOT = Path(__file__).resolve().parents[1]
SECRET = "SECRETVALUE-91be"
VOLUMES = {"synapse_callstate_state": "state.db", "synapse_callstate-audit": None, "synapse_console_data": "console.sqlite3",
           "synapse_knowledge-data": "answers.db", "synapse_studio-data": "studio.db", "synapse_studio-audit": None}


def db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE t(x)")
    c.execute("INSERT INTO t VALUES ('row')")
    c.commit()
    c.close()


def repo(tmp_path, volumes=VOLUMES) -> tuple[Path, dict]:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    for s in ("backup.sh", "backup_store.py", "audit_verify.py", "callstate_pg.sh"):
        shutil.copy(ROOT / "scripts" / s, root / "scripts" / s)
    os.symlink(ROOT / "synapse", root / "synapse")
    db(root / "results" / "stack" / "memory" / "memory.db")
    (root / "results" / "stack" / "callstate").mkdir(parents=True)
    (root / "results" / "stack" / "callstate" / "audit.jsonl").write_text("{}\n")
    (root / "results" / "stack" / "staff_token").write_text(SECRET)
    (root / "results" / "stack" / "connectors").mkdir()
    (root / "results" / "stack" / "connectors" / "connectors.json").write_text(SECRET)
    (root / ".secrets" / "langfuse").mkdir(parents=True)
    (root / ".secrets" / "langfuse" / "secret_key").write_text(SECRET)
    (root / ".env").write_text(f"X={SECRET}\n")
    (root / ".pki" / "ca").mkdir(parents=True)
    (root / ".pki" / "ca" / "ca.key").write_text(SECRET)
    vols = tmp_path / "volumes"
    for name, need in volumes.items():
        (vols / name).mkdir(parents=True)
        if need:
            db(vols / name / need)
    b = tmp_path / "bin"
    b.mkdir()
    log = tmp_path / "podman.log"
    fake = b / "podman"
    fake.write_text(f'''#!/bin/sh
echo "$*" >> "{log}"
case "$1" in
  volume) [ "$2" = exists ] && [ -d "{vols}/$3" ] && exit 0; exit 1 ;;
  exec) echo PGDUMP; exit "${{PGDUMP_RC:-0}}" ;;
  run) for a in "$@"; do case "$a" in *:/src:ro) s="{vols}/${{a%%:/src:ro}}" ;; *:/out) o="${{a%:/out}}" ;; esac; done
       exec "{sys.executable}" "{root}/scripts/backup_store.py" snapshot "$s" "$o" ;;
esac
exit 99
''')
    fake.chmod(0o755)
    for name, log in (("callstate", "synapse_callstate-audit/callstate"), ("studio", "synapse_studio-audit")):
        if (vols / log.split("/")[0]).is_dir():
            chain(root, name, vols / log)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "PYTHON": sys.executable, "BACKUP_ROOT": str(tmp_path / "backups")}
    return root, env


def run(root, env, **extra):
    return subprocess.run(["sh", str(root / "scripts" / "backup.sh")], capture_output=True, text=True, timeout=60, env={**env, **extra})


def calls(tmp_path) -> list[str]:
    f = tmp_path / "podman.log"
    return f.read_text().splitlines() if f.exists() else []


def only(tmp_path) -> Path:
    (d,) = [p for p in (tmp_path / "backups").iterdir()]
    return d


def test_a_backup_holds_every_store_and_no_credential(tmp_path):
    root, env = repo(tmp_path)
    r = run(root, env)
    assert r.returncode == 0, r.stdout + r.stderr
    b = only(tmp_path)
    everything = b"".join(p.read_bytes() for p in (tmp_path / "backups").rglob("*") if p.is_file())
    assert SECRET.encode() not in everything
    m = json.loads((b / "manifest.json").read_text())
    assert m["status"] == "ok" and m["langfuse"] == "skipped"
    assert m["stores"] == {"memory": "ok", "callstate-data": "ok", "callstate-state": "ok", "callstate-audit": "ok", "console": "ok",
                           "knowledge": "ok", "studio": "ok", "studio-audit": "ok", "tools-audit": "absent", "retrieval": "absent"}
    assert (b / "callstate-state" / "state.db").is_file() and (b / "memory" / "memory.db").is_file()
    assert oct(b.stat().st_mode & 0o777) == "0o700"
    for c in calls(tmp_path):
        assert c.split()[0] in ("volume", "run") and (c.startswith("volume exists ") or ("--network none" in c and ":/src:ro" in c and "--rm" in c))


def test_a_missing_volume_fails_the_backup_and_is_never_mounted(tmp_path):
    vols = {k: v for k, v in VOLUMES.items() if k != "synapse_console_data"}
    root, env = repo(tmp_path, vols)
    r = run(root, env)
    assert r.returncode == 1
    m = json.loads((only(tmp_path) / "manifest.json").read_text())
    assert m["status"] == "failed" and m["stores"]["console"] == "missing"
    assert not [c for c in calls(tmp_path) if c.startswith("run") and "synapse_console_data" in c]


def test_a_store_without_its_database_is_missing(tmp_path):
    vols = {**VOLUMES, "synapse_studio-data": None}
    root, env = repo(tmp_path, vols)
    assert run(root, env).returncode == 1
    assert json.loads((only(tmp_path) / "manifest.json").read_text())["stores"]["studio"] == "missing"


def test_old_backups_are_pruned_to_the_keep_count(tmp_path):
    root, env = repo(tmp_path)
    br = tmp_path / "backups"
    for n in ("20250101-000000", "20250102-000000", "notes"):
        (br / n).mkdir(parents=True)
        (br / n / "manifest.json").write_text('{"status":"ok"}')
    (br / "20250103-000000.partial").mkdir()
    assert run(root, env, BACKUP_KEEP="2").returncode == 0
    left = sorted(p.name for p in br.iterdir())
    assert "20250101-000000" not in left and "20250102-000000" in left and "notes" in left and len(left) == 3


def test_failed_backups_never_push_out_good_ones(tmp_path):
    root, env = repo(tmp_path)
    br = tmp_path / "backups"
    (br / "20250101-000000").mkdir(parents=True)
    (br / "20250101-000000" / "manifest.json").write_text('{"status":"ok"}')
    for n in ("20250102-000000", "20250103-000000"):
        (br / n).mkdir()
        (br / n / "manifest.json").write_text('{"status":"failed"}')
    assert run(root, env, BACKUP_KEEP="2").returncode == 0
    assert len([p for p in br.iterdir()]) == 4


def test_a_failed_oldest_backup_inside_the_window_does_not_fail_the_run(tmp_path):
    root, env = repo(tmp_path)
    br = tmp_path / "backups"
    (br / "20250101-000000").mkdir(parents=True)
    (br / "20250101-000000" / "manifest.json").write_text('{"status":"failed"}')
    (br / "20250102-000000.partial").mkdir()
    r = run(root, env, BACKUP_KEEP="3")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in br.iterdir())[0] == "20250101-000000" and not (br / "20250102-000000.partial").exists()


def test_a_second_run_waits_its_turn_and_never_prunes_the_first(tmp_path):
    root, env = repo(tmp_path)
    br = tmp_path / "backups"
    (br / ".lock").mkdir(parents=True)
    (br / "20250102-000000.partial").mkdir()
    r = run(root, env)
    assert r.returncode == 3 and "another backup is running" in r.stderr
    assert sorted(p.name for p in br.iterdir()) == [".lock", "20250102-000000.partial"]


def test_a_finished_run_releases_the_lock(tmp_path):
    root, env = repo(tmp_path)
    assert run(root, env).returncode == 0
    assert not (tmp_path / "backups" / ".lock").exists()


def test_a_run_in_the_same_second_as_a_finished_one_gets_its_own_folder(tmp_path):
    root, env = repo(tmp_path)
    n = tmp_path / "date-calls"
    real = subprocess.run(["sh", "-c", "command -v date"], capture_output=True, text=True).stdout.strip()
    fake = tmp_path / "bin" / "date"
    fake.write_text(f'''#!/bin/sh
case "$*" in *%Y%m%d-%H%M%S*) c=$(cat "{n}" 2>/dev/null || echo 0); echo $((c + 1)) > "{n}"; printf '20260101-00000%s\\n' "$c" ;;
  *) exec {real} "$@" ;; esac
''')
    fake.chmod(0o755)
    br = tmp_path / "backups"
    (br / "20260101-000000").mkdir(parents=True)
    (br / "20260101-000000" / "manifest.json").write_text('{"status":"ok"}')
    assert run(root, env).returncode == 0
    assert sorted(p.name for p in br.iterdir()) == ["20260101-000000", "20260101-000001"]
    assert sorted(p.name for p in (br / "20260101-000000").iterdir()) == ["manifest.json"]


def test_langfuse_is_dumped_only_when_asked_and_with_no_password_argument(tmp_path):
    root, env = repo(tmp_path)
    run(root, env)
    assert not [c for c in calls(tmp_path) if c.startswith("exec")]
    shutil.rmtree(tmp_path / "backups")
    assert run(root, env, BACKUP_LANGFUSE="1").returncode == 0
    (ex,) = [c for c in calls(tmp_path) if c.startswith("exec")]
    assert ex == "exec synapse-langfuse-postgres-1 pg_dump -U postgres --format=custom postgres"
    b = only(tmp_path)
    assert json.loads((b / "manifest.json").read_text())["langfuse"] == "ok" and (b / "langfuse" / "postgres.dump").read_text() == "PGDUMP\n"


def test_callstate_postgres_is_dumped_only_when_asked(tmp_path):
    root, env = repo(tmp_path)
    run(root, env)
    assert json.loads((only(tmp_path) / "manifest.json").read_text())["callstate_pg"] == "skipped"
    shutil.rmtree(tmp_path / "backups")
    assert run(root, env, BACKUP_CALLSTATE_PG="1").returncode == 0
    ex, voice = [c for c in calls(tmp_path) if c.startswith("exec")]
    assert ex == "exec synapse-callstate-postgres-1 pg_dump -h /tmp -U postgres --format=custom callstate"
    assert voice.startswith("exec synapse-callstate-postgres-1 psql ") and "voice_optout" in voice
    b = only(tmp_path)
    assert (b / "callstate-pg" / "voice.json").stat().st_mode & 0o777 == 0o600
    (dump,) = (b / "callstate-pg").glob("*.dump")
    assert json.loads((b / "manifest.json").read_text())["callstate_pg"] == "ok" and dump.read_text() == "PGDUMP\n"
    shutil.rmtree(tmp_path / "backups")
    assert run(root, env, BACKUP_CALLSTATE_PG="1", PGDUMP_RC="1").returncode != 0  # a failed dump fails the backup


def test_a_persisted_postgres_store_is_dumped_without_being_asked(tmp_path):
    root, env = repo(tmp_path)
    (root / ".env").write_text(f"X={SECRET}\nSTORE_BACKEND=postgres\n")
    assert run(root, env).returncode == 0
    assert json.loads((only(tmp_path) / "manifest.json").read_text())["callstate_pg"] == "ok"


def test_a_broken_audit_chain_is_recorded(tmp_path):
    root, env = repo(tmp_path)
    (tmp_path / "volumes" / "synapse_callstate-audit" / "audit-000001.jsonl").write_text('{"not": "a chain row"}\n')
    r = run(root, env)
    m = json.loads((only(tmp_path) / "manifest.json").read_text())
    assert m["audit"] == {"callstate": "broken", "studio": "ok"}, r.stdout


def chain(root: Path, name: str, log_dir: Path):
    """A real signed chain with the key folder scripts/stack.sh would make for `name`."""
    keys = root / ".secrets" / "audit" / name
    keygen(keys, if_absent=True)
    c = Chain(name, log_dir, KeyRing(keys))
    c.open()
    c.close()


def tamper(log_dir: Path):
    (seg,) = log_dir.glob("audit-*.jsonl")
    seg.write_text(seg.read_text().replace('"decision":"', '"decision":"x', 1))


def services(root, vols):
    """Each chain where its service writes it: call-state under $AUDIT_DIR/callstate, remove-customer under demo-admin,
    the studio at the volume root, each tools worker under chain/w-<pid>-<hex>."""
    env = {"AUDIT_DIR": str(vols / "synapse_callstate-audit")}
    own_audit_dir(env)
    assert (Path(env["AUDIT_DIR"]) / "chain.head").is_file()  # repo() wrote it where the service does
    chain(root, "callstate", vols / "synapse_callstate-audit" / "demo-admin")
    chain(root, "tools", vols / "synapse_tools-audit" / "chain" / "w-1-ab")


def audit_of(tmp_path, root, env) -> dict:
    shutil.rmtree(tmp_path / "backups", ignore_errors=True)
    r = run(root, env)
    audit = json.loads((only(tmp_path) / "manifest.json").read_text())["audit"]
    assert r.returncode == ("broken" in audit.values()), r.stdout + r.stderr
    return audit


@pytest.mark.parametrize("where,name", [("synapse_callstate-audit/callstate", "callstate"), ("synapse_callstate-audit/demo-admin", "callstate"),
                                        ("synapse_studio-audit", "studio"), ("synapse_tools-audit/chain/w-1-ab", "tools")])
def test_a_tampered_chain_is_found_where_its_service_writes_it(tmp_path, where, name):
    root, env = repo(tmp_path, {**VOLUMES, "synapse_tools-audit": None})
    services(root, tmp_path / "volumes")
    clean = {"callstate": "ok", "studio": "ok", "tools": "ok"}
    assert audit_of(tmp_path, root, env) == clean
    tamper(tmp_path / "volumes" / where)
    assert audit_of(tmp_path, root, env) == {**clean, name: "broken"}


@pytest.mark.parametrize("gone,name", [("synapse_callstate-audit/callstate", "callstate"), ("synapse_studio-audit", "studio")])
def test_an_expected_chain_with_no_rows_is_not_ok(tmp_path, gone, name):
    root, env = repo(tmp_path, {**VOLUMES, "synapse_tools-audit": None})
    services(root, tmp_path / "volumes")
    for f in (tmp_path / "volumes" / gone).iterdir():
        f.unlink()
    assert audit_of(tmp_path, root, env)[name] == "broken"


@pytest.mark.parametrize("break_it", ["tampered", "emptied", "removed"])
def test_a_bad_audit_chain_fails_the_run_and_keeps_the_backup(tmp_path, break_it):
    root, env = repo(tmp_path)
    services(root, tmp_path / "volumes")
    d = tmp_path / "volumes" / "synapse_callstate-audit" / "callstate"
    if break_it == "tampered":
        tamper(d)
    else:
        shutil.rmtree(d)
        if break_it == "removed":  # nothing left at all
            shutil.rmtree(d.parent / "demo-admin")
    r = run(root, env)
    b = only(tmp_path)
    m = json.loads((b / "manifest.json").read_text())
    assert r.returncode == 1 and m["status"] == "failed" and m["audit"]["callstate"] == "broken", r.stdout
    assert (b / "studio" / "studio.db").is_file() and (b / "callstate-audit").is_dir()


@pytest.mark.parametrize("content,want,rc", [((), "unused", 0), (("chain/w-1-ab/",), "unused", 0),
                                             (("tools-audit.jsonl",), "missing", 1), (("chain/stray",), "broken", 1)])
def test_a_tools_volume_is_unused_only_while_it_holds_no_file(tmp_path, content, want, rc):
    root, env = repo(tmp_path, {**VOLUMES, "synapse_tools-audit": None})
    keygen(root / ".secrets" / "audit" / "tools")
    for c in content:
        p = tmp_path / "volumes" / "synapse_tools-audit" / c
        (p if c.endswith("/") else p.parent).mkdir(parents=True, exist_ok=True)
        if not c.endswith("/"):
            p.write_text("{}\n")
    r = run(root, env)
    assert r.returncode == rc and json.loads((only(tmp_path) / "manifest.json").read_text())["audit"]["tools"] == want, r.stdout


def test_a_chain_with_no_key_folder_fails_the_run(tmp_path):
    root, env = repo(tmp_path)
    shutil.rmtree(root / ".secrets" / "audit" / "studio")
    r = run(root, env)
    m = json.loads((only(tmp_path) / "manifest.json").read_text())
    assert r.returncode == 1 and m["status"] == "failed" and m["audit"]["studio"] == "no_keys", r.stdout


def test_failed_backups_are_capped_and_the_newest_good_one_stays(tmp_path):
    root, env = repo(tmp_path)
    br = tmp_path / "backups"
    for day, status in enumerate(("ok", "failed", "failed", "failed"), 1):
        (br / f"2025010{day}-000000").mkdir(parents=True)
        (br / f"2025010{day}-000000" / "manifest.json").write_text(f'{{"status":"{status}"}}')
    shutil.rmtree(root / ".secrets" / "audit" / "studio")  # this run fails too
    assert run(root, env, BACKUP_KEEP="2").returncode == 1
    old = sorted(p.name for p in br.iterdir())[:-1]
    assert old == ["20250101-000000", "20250104-000000"]
