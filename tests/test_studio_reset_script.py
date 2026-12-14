"""scripts/studio_reset.sh run for real with podman replaced by a shim on PATH. The shim records each call and runs the wipe code
(`python -I -c`) on the host with /data and /published pointed at fixture folders. Nothing here reaches a container or a volume."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "studio_reset.sh"
DB_FILES = ("studio.db", "studio.db-wal", "studio.db-shm", "studio.db-journal", "seed.request", "seed.result")


def setup(tmp_path):
    data, pub, b = tmp_path / "data", tmp_path / "published", tmp_path / "bin"
    for d in (data, pub, b):
        d.mkdir()
    for f in DB_FILES:
        (data / f).write_text("x")
    (pub / "bundle-000001").mkdir()
    (pub / "bundle-000001" / "m.json").write_text("{}")
    (pub / "CURRENT").write_text("c")
    (b / "podman").write_text(f'''#!/bin/sh
printf '%s\\n' "$*" | head -1 >> "{tmp_path}/podman.log"
case "$1" in
  run) while [ "$1" != python ]; do shift; done; shift 3   # python -I -c
       code="$(printf '%s' "$1" | sed 's#"/data"#"{data}"#; s#"/published"#"{pub}"#')"; shift
       exec "{sys.executable}" -I -c "$code" "$@" ;;
  exec) shift; case "$1" in -i) cat > "{tmp_path}/stdin.json" ;; esac ;;
esac
''')
    (b / "podman").chmod(0o755)
    (tmp_path / "root" / "scripts").mkdir(parents=True)  # a copy of the script finds its seed folders here: an overlay written for a test never lands in the repo, where a parallel scan of seed/ would see it
    (tmp_path / "root" / "scripts" / SCRIPT.name).write_text(SCRIPT.read_text())
    (tmp_path / "root" / "seed" / "slates").mkdir(parents=True)
    (tmp_path / "root" / "seed" / "sample-bank").symlink_to(ROOT / "seed" / "sample-bank")
    return data, pub, {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "TEST_ROOT": str(tmp_path / "root")}


def run(env, *args):
    return subprocess.run(["sh", f"{env['TEST_ROOT']}/scripts/{SCRIPT.name}", *args], capture_output=True, text=True, timeout=60, env=env, cwd=ROOT)


def calls(tmp_path):
    f = tmp_path / "podman.log"
    return f.read_text().splitlines() if f.exists() else []


def test_without_yes_changes_nothing_and_exits_3(tmp_path):
    data, pub, env = setup(tmp_path)
    r = run(env, "base")
    assert r.returncode == 3 and "studio.db-wal" in r.stdout and "every child of /published" in r.stdout
    assert calls(tmp_path) == [] and (data / "studio.db").exists() and (pub / "CURRENT").exists()


def test_bad_names_and_missing_overlay_touch_nothing(tmp_path):
    _, _, env = setup(tmp_path)
    for bad in ("Up", "1a", "a b", "../x", "x" * 42, ""):
        assert run(env, bad, "--yes").returncode == 2, bad
    r = run(env, "no_such_demo_xyz", "--yes")
    assert r.returncode == 2 and "no overlay folder" in r.stderr
    assert run(env, "base", "--no").returncode == 2
    assert calls(tmp_path) == []


def test_yes_base_deletes_exactly_the_list_and_orders_the_calls(tmp_path):
    data, pub, env = setup(tmp_path)
    r = run(env, "base", "--yes")
    assert r.returncode == 0, r.stderr
    assert sorted(l.split()[1] for l in r.stdout.splitlines() if l.startswith("deleted")) == sorted(
        [str(data / f) for f in DB_FILES] + [str(pub / "CURRENT"), str(pub / "bundle-000001")])
    assert list(data.iterdir()) == [] and list(pub.iterdir()) == [] and pub.is_dir()
    c = [x.split(" ")[0:2] for x in calls(tmp_path)]
    assert c[:3] == [["stop", "synapse-callstate-1"], ["stop", "synapse-studio-assistant-1"], ["stop", "synapse-studio-1"]]
    assert calls(tmp_path)[3].startswith("run --rm --network none --read-only --tmpfs /tmp --user app")
    assert calls(tmp_path)[4:] == ["start synapse-studio-1 synapse-studio-assistant-1", "healthcheck run synapse-studio-1",
                                   "exec -i synapse-studio-1 python -m synapse.studio.seed --stdin", "start synapse-callstate-1"]
    base = json.loads((tmp_path / "stdin.json").read_text())  # ONE payload: the base agents and seed/sample-bank/mcp-apps
    assert {"crm_profile", "delivery_track"} <= set(base["tool"]) and set(base["binding"]) == {"mcp_demo"}
    assert {"front_door", "general_help", "lost_card", "products_loans", "mcp_demo_agent"} <= set(base["agent"])
    assert base["binding"]["mcp_demo"]["number"] is None and "drafts" not in base


def test_overlay_is_assembled_in_kind_order_and_callstate_starts_last(tmp_path):
    _, _, env = setup(tmp_path)
    demo = Path(env["TEST_ROOT"]) / "seed" / "slates" / "zz_reset_test"
    try:
        for kind, name, body in (("flow", "f1", {"z": 3}), ("agent", "a1", {"x": 1}), ("tool", "t1", {"y": 2}), ("other", "o", {})):
            (demo / kind).mkdir(parents=True, exist_ok=True)
            (demo / kind / f"{name}.json").write_text(json.dumps(body))
        r = run(env, "zz_reset_test", "--yes")
    finally:
        for p in sorted(demo.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink()
        demo.rmdir()
    assert r.returncode == 0, r.stderr
    got = json.loads((tmp_path / "stdin.json").read_text())
    assert got["tool"]["t1"] == {"y": 2} and got["agent"]["a1"] == {"x": 1} and got["flow"]["f1"] == {"z": 3}
    assert {"front_door", "mcp_demo_agent"} <= set(got["agent"]) and "crm_profile" in got["tool"]  # base and _base merged in
    assert calls(tmp_path)[-2:] == ["exec -i synapse-studio-1 python -m synapse.studio.seed --stdin", "start synapse-callstate-1"]


def test_draft_files_go_under_drafts_and_the_dry_run_lists_base(tmp_path):
    _, _, env = setup(tmp_path)
    demo = Path(env["TEST_ROOT"]) / "seed" / "slates" / "zz_reset_test"
    try:
        (demo / "agent").mkdir(parents=True)
        (demo / "agent" / "d1.draft.json").write_text(json.dumps({"x": 1}))
        (demo / "agent" / "a1.json").write_text(json.dumps({"y": 2}))
        r = run(env, "zz_reset_test", "--yes")
        dry = run(env, "zz_reset_test")
    finally:
        for p in sorted(demo.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink()
        demo.rmdir()
    assert r.returncode == 0, r.stderr
    got = json.loads((tmp_path / "stdin.json").read_text())
    assert got["agent"]["a1"] == {"y": 2} and got["drafts"] == {"agent": {"d1": {"x": 1}}}
    assert dry.returncode == 3 and "seed/sample-bank/mcp-apps" in dry.stdout
    for text in ("replay watermark resets", "pointer_stale", "queue 'general' and presence", "set an agent Ready (heartbeat under 45 s)", "STACK_MTLS=1 STACK_MCP=1"):
        assert text in dry.stdout, text


def test_unexpected_entry_in_data_is_refused_and_nothing_deleted(tmp_path):
    data, pub, env = setup(tmp_path)
    (data / "slates").mkdir()
    r = run(env, "base", "--yes")
    assert r.returncode == 1 and "slates" in r.stderr and "FAILED at: 2 wipe" in r.stderr and "callstate-1 is left stopped" in r.stderr
    assert (data / "studio.db").exists() and (pub / "CURRENT").exists()
    assert not any(c.startswith(("start", "exec")) for c in calls(tmp_path))


def test_symlink_child_is_refused(tmp_path):
    data, pub, env = setup(tmp_path)
    (pub / "evil").symlink_to(tmp_path)
    r = run(env, "base", "--yes")
    assert r.returncode == 1 and "symlink" in r.stderr and (data / "studio.db").exists()


def test_second_run_is_idempotent_and_never_destructive(tmp_path):
    data, pub, env = setup(tmp_path)
    assert run(env, "base", "--yes").returncode == 0
    r = run(env, "base", "--yes")
    assert r.returncode == 0 and "deleted" not in r.stdout
    for c in calls(tmp_path):
        assert c.split()[0] in ("stop", "run", "start", "healthcheck", "exec")
        assert not {"rm", "volume", "prune", "down", "compose", "-v"} & set(c.split()) or c.startswith("run ")
    code = "\n".join(l for l in SCRIPT.read_text().splitlines() if "command podman" in l)
    for bad in (" rm ", " volume", "prune", "compose", " down"):
        assert bad not in code


def test_a_name_in_two_seed_folders_is_refused_and_nothing_is_sent(tmp_path):
    _, _, env = setup(tmp_path)
    demo = Path(env["TEST_ROOT"]) / "seed" / "slates" / "zz_reset_test"
    try:
        (demo / "agent").mkdir(parents=True)
        (demo / "agent" / "front_door.json").write_text("{}")
        r = run(env, "zz_reset_test", "--yes")
    finally:
        for p in sorted(demo.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink()
        demo.rmdir()
    assert r.returncode != 0 and "agent/front_door is in two seed folders" in r.stderr and not (tmp_path / "stdin.json").exists()


def test_seed_only_skips_the_wipe_and_passes_seed_workers(tmp_path):
    data, pub, env = setup(tmp_path)
    r = run({**env, "SEED_WORKERS": "1"}, "base", "--yes", "--seed-only")
    assert r.returncode == 0, r.stderr
    assert (data / "studio.db").exists() and (pub / "CURRENT").exists()  # nothing deleted
    assert calls(tmp_path) == ["exec -i -e SEED_WORKERS=1 synapse-studio-1 python -m synapse.studio.seed --stdin", "start synapse-callstate-1"]
    assert "--seed-only" in run(env, "base", "--seed-only").stdout
