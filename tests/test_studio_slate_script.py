"""scripts/studio_slate.sh run for real with podman replaced by a shim on PATH. The shim records each call and runs the container's
`python -I -c` code on the host with /data pointed at a fixture folder. Nothing here reaches a container, a volume or the podman machine."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "studio_slate.sh"


def env_for(tmp_path, studio_db="/data/studio.db"):
    data = tmp_path / "data"
    (data / "slates").mkdir(parents=True)
    c = sqlite3.connect(data / "studio.db")
    c.execute("CREATE TABLE t(x)")
    c.execute("INSERT INTO t VALUES ('row')")
    c.commit()
    c.close()
    b = tmp_path / "bin"
    b.mkdir()
    fake = b / "podman"
    fake.write_text(f'''#!/bin/sh
printf '%s\\n' "$*" | head -1 >> "{tmp_path}/podman.log"
[ "$1" = exec ] || exit 99
shift
case "$1" in -i) cat > "{tmp_path}/stdin.json"; shift ;; esac
shift  # container name
case "$1" in
  printenv) echo "{studio_db}" ;;
  python) shift
    if [ "$1" = -I ]; then shift 2; code="$(printf '%s' "$1" | sed 's#/data#{data}#g')"; shift
      a1="$(printf '%s' "$1" | sed 's#^/data#{data}#')"; a2="$(printf '%s' "${{2-}}" | sed 's#^/data#{data}#')"
      exec "{sys.executable}" -I -c "$code" "$a1" "$a2"; fi ;;
esac
''')
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUDIO_")}
    return data, {**env, "PATH": f"{b}:{os.environ['PATH']}"}


def run(env, *args, **extra):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, timeout=60, env={**env, **extra})


def calls(tmp_path):
    f = tmp_path / "podman.log"
    return f.read_text().splitlines() if f.exists() else []


def test_bad_names_and_commands_are_refused(tmp_path):
    _, env = env_for(tmp_path)
    for bad in ("main", "Up", "1a", "a-b", "x" * 33, "../x"):
        assert run(env, "new", bad).returncode == 2, bad
        assert run(env, "use", bad).returncode == 2 or bad == "main"
    assert run(env, "new", "ok", "--from", "Bad").returncode == 2
    assert run(env, "frobnicate").returncode == 2
    assert run(env).returncode == 2
    assert calls(tmp_path) == []


def test_new_makes_only_an_empty_folder(tmp_path):
    data, env = env_for(tmp_path)
    r = run(env, "new", "s1")
    assert r.returncode == 0, r.stderr
    assert (data / "slates" / "s1").is_dir() and not list((data / "slates" / "s1").iterdir())


def test_new_from_main_and_from_a_slate_copies_the_db(tmp_path):
    data, env = env_for(tmp_path)
    assert run(env, "new", "a", "--from", "main").returncode == 0
    assert run(env, "new", "b", "--from", "a").returncode == 0
    for n in "ab":
        assert sqlite3.connect(data / "slates" / n / "studio.db").execute("SELECT x FROM t").fetchall() == [("row",)]
        assert [p.name for p in (data / "slates" / n).iterdir()] == ["studio.db"]


def test_new_refuses_an_existing_slate_and_a_missing_source(tmp_path):
    data, env = env_for(tmp_path)
    (data / "slates" / "s1").mkdir()
    (data / "slates" / "s1" / "keep").write_text("x")
    r = run(env, "new", "s1")
    assert r.returncode != 0 and "already exists" in r.stderr
    assert (data / "slates" / "s1" / "keep").read_text() == "x"
    r = run(env, "new", "s2", "--from", "nope")
    assert r.returncode != 0 and "missing" in r.stderr
    assert not (data / "slates" / "s2").exists()


def test_use_prints_exports_and_the_recreate_command(tmp_path):
    data, env = env_for(tmp_path)
    (data / "slates" / "s1").mkdir()
    r = run(env, "use", "s1")
    assert r.returncode == 0
    assert "export STUDIO_DB_PATH=/data/slates/s1/studio.db" in r.stdout
    assert "export STUDIO_PUBLISHED_PATH=/published/slates/s1" in r.stdout
    assert "scripts/stack.sh recreate studio studio-assistant callstate" in r.stdout
    assert "exists" in r.stderr
    assert run(env, "use", "ghost").returncode == 1


def test_use_main_prints_unset(tmp_path):
    _, env = env_for(tmp_path)
    r = run(env, "use", "main")
    assert r.returncode == 0 and "unset STUDIO_DB_PATH STUDIO_PUBLISHED_PATH" in r.stdout
    assert "recreate studio studio-assistant callstate" in r.stdout


def test_list_shows_main_and_slates(tmp_path):
    data, env = env_for(tmp_path)
    (data / "slates" / "zz").mkdir()
    (data / "slates" / "aa").mkdir()
    assert run(env, "list").stdout.split() == ["main", "aa", "zz"]


def test_status_matches_and_flags_a_mismatch(tmp_path):
    _, env = env_for(tmp_path)
    r = run(env, "status")
    assert r.returncode == 0 and "main" in r.stdout and "match" in r.stdout
    r = run(env, "status", STUDIO_DB_PATH="/data/slates/s1/studio.db")
    assert r.returncode == 1 and "s1" in r.stdout and "MISMATCH" in r.stderr
    _, env2 = env_for(tmp_path / "two", "/data/slates/s1/studio.db")
    assert run(env2, "status", STUDIO_DB_PATH="/data/slates/s1/studio.db").returncode == 0


def test_seed_without_an_overlay_runs_the_base_seed(tmp_path):
    _, env = env_for(tmp_path)
    run(env, "seed")
    assert calls(tmp_path) == ["exec synapse-studio-1 python -m synapse.studio.seed"]


def test_seed_overlay_pipes_one_json(tmp_path):
    _, env = env_for(tmp_path)
    ov = tmp_path / "ov"
    for kind, name, body in (("agent", "a1", {"x": 1}), ("tool", "t1", {"y": 2}), ("flow", "f1", {"z": 3}), ("other", "o", {})):
        (ov / kind).mkdir(parents=True, exist_ok=True)
        (ov / kind / f"{name}.json").write_text(json.dumps(body))
    r = run(env, "seed", str(ov))
    assert r.returncode == 0 and "paid model evals" in r.stderr
    assert json.loads((tmp_path / "stdin.json").read_text()) == {"tool": {"t1": {"y": 2}}, "agent": {"a1": {"x": 1}}, "flow": {"f1": {"z": 3}}}
    assert calls(tmp_path) == ["exec -i synapse-studio-1 python -m synapse.studio.seed --stdin"]
    assert run(env, "seed", str(tmp_path / "missing")).returncode == 2


def test_no_destructive_call_ever_appears(tmp_path):
    data, env = env_for(tmp_path)
    ov = tmp_path / "ov" / "agent"
    ov.mkdir(parents=True)
    (ov / "a.json").write_text("{}")
    for args in (("new", "s1"), ("new", "s2", "--from", "main"), ("use", "s1"), ("use", "main"), ("status",), ("list",), ("seed",), ("seed", str(tmp_path / "ov"))):
        run(env, *args)
    for c in calls(tmp_path):
        assert c.startswith("exec ") and not any(w in c.split() for w in ("rm", "volume", "prune", "down", "stop", "kill"))
    assert "rm -" not in SCRIPT.read_text() and "podman rm" not in SCRIPT.read_text()
