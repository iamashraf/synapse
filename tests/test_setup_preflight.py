"""scripts/preflight: the sizing comes from the compose limits, and each failed check is one line with its fix."""
import json
import re
import shutil
from argparse import Namespace
from pathlib import Path


from synapse.audit.keys import keygen
from synapse.setup import compose, preflight
from synapse.setup.registry import REGISTRY
from synapse.setup.ctx import RunResult
from tests.setup_helpers import FakeRunner, make_ctx, seed_secrets

ROOT = Path(__file__).resolve().parents[1]


def _world(tmp_path, *, machine=None, busy=(), manifest_rc=0, corpus=True, ant=True, podman=True, mounts=None):
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    cfg = tmp_path / "machine"
    cfg.mkdir()
    mounts = [str(tmp_path.resolve()), str(tmp_path.resolve() / "home/.config/anthropic")] if mounts is None else mounts
    (cfg / "m.json").write_text(json.dumps({"Mounts": [{"Source": s} for s in mounts]}))
    info = {"Name": "m", "State": "running", "ConfigDir": {"Path": str(cfg)}, "Resources": {"CPUs": 8, "Memory": 32768, "DiskSize": 100}, **(machine or {})}

    def answer(argv):
        if argv[0] == "podman" and not podman:
            return RunResult(127, "")
        if argv[:3] == ["podman", "machine", "inspect"]:
            return RunResult(0, json.dumps([info]))
        if argv[0] == "podman" and argv[1] == "ps":
            return RunResult(0, "")
        if argv[0] == "lsof":
            return RunResult(0 if any(f":{p}" in " ".join(argv) for p in busy) else 1, "")
        if "verify_manifest.py" in " ".join(argv):
            return RunResult(manifest_rc, "missing models/x.onnx\n")
        return RunResult(0, "")
    ctx, paths = make_ctx(tmp_path, FakeRunner(answer), platform="darwin")
    ctx.env = {"HOME": str(tmp_path.resolve() / "home")}
    seed_secrets(paths)
    for c in (c for c in REGISTRY if c.kind == "audit"):
        for f in (paths.root / c.location).iterdir():
            f.unlink()
        keygen(paths.root / c.location)
    if corpus:
        (paths.out_dir / "knowledge/docs").mkdir(parents=True)
        (paths.out_dir / "knowledge/docs/a.md").write_text("x")
    if ant:
        (paths.ant_dir / "credentials").mkdir(parents=True)
        (paths.ant_dir / "credentials/default.json").write_text("{}")
        (paths.ant_dir / "credentials/default.json").chmod(0o600)
    return ctx, paths


def _run(ctx, extra=None):
    rc = preflight.run(Namespace(), ctx, {**ctx.env, **(extra or {})})
    return rc, ctx.out.getvalue(), ctx.err.getvalue()


def test_sizing_is_the_sum_of_the_compose_memory_limits_times_replicas():
    svcs = {"a": {"mem_limit": "512m", "cpus": 0.5}, "b": {"mem_limit": "2g", "cpus": "${AGENT_CPUS:-2.0}", "replicas": 2}}
    assert preflight.sizing(svcs, {}) == (512 + 2 * 2048 * 1, 2)
    base = compose.active(compose.merged_services(compose.stack_files(ROOT, {})), set())
    demo = compose.active(compose.merged_services(compose.stack_files(ROOT, {"demo": True})), set())
    assert preflight.sizing(demo, {})[0] > preflight.sizing(base, {})[0] > 8 * 1024  # the demo overlay raises tts to 8g


def test_ports_come_from_the_compose_files_plus_whisper():
    base = compose.active(compose.merged_services(compose.stack_files(ROOT, {})), set())
    got = preflight.ports(base, {"tts_mlx": False})
    assert {(8800, "tcp"), (9980, "tcp"), (9982, "udp"), (3000, "tcp"), (8900, "tcp"), (8711, "tcp")} <= set(got)
    assert (8713, "tcp") in preflight.ports(base, {"tts_mlx": True})


def test_a_ready_machine_passes_silently(tmp_path):
    ctx, _ = _world(tmp_path)
    rc, out, err = _run(ctx)
    assert (rc, err) == (0, "") and "preflight ok" in out and re.search(r"needs: \d+ MiB memory", out)


def test_no_podman_is_one_line_with_the_install_command(tmp_path):
    ctx, _ = _world(tmp_path, podman=False)
    rc, _, err = _run(ctx)
    assert rc == 1 and "FAIL podman: podman is not installed -- fix: brew install podman" in err


def test_stopped_machine_says_start_it(tmp_path):
    ctx, _ = _world(tmp_path, machine={"State": "stopped"})
    rc, _, err = _run(ctx)
    assert rc == 1 and "fix: podman machine start" in err


def test_a_small_machine_names_each_shortfall(tmp_path):
    ctx, _ = _world(tmp_path, machine={"Resources": {"CPUs": 1, "Memory": 1024, "DiskSize": 10}})
    rc, _, err = _run(ctx)
    assert rc == 1
    for cid in ("machine.cpus", "machine.memory", "machine.disk"):
        assert f"FAIL {cid}:" in err
    disk = next(l for l in err.splitlines() if "machine.disk" in l)
    assert "minimum" in disk and preflight.DISK_BASIS in disk


def test_the_disk_floors_are_printed_as_estimated_minimums(tmp_path):
    ctx, _ = _world(tmp_path)
    _, out, _ = _run(ctx)
    assert f"{preflight.MIN_VM_DISK_GIB} GiB VM disk minimum" in out and preflight.DISK_BASIS in out


def test_a_path_outside_every_vm_mount_is_one_line_naming_the_folder(tmp_path):
    ctx, _ = _world(tmp_path, mounts=["/nowhere"])
    rc, _, err = _run(ctx)
    lines = [l for l in err.splitlines() if "machine.mounts" in l]
    assert rc == 1 and len(lines) == 1 and f"add {tmp_path.resolve()}" in lines[0]


def test_a_busy_port_names_the_port(tmp_path):
    ctx, _ = _world(tmp_path, busy=(9980,))
    rc, _, err = _run(ctx)
    assert rc == 1 and "port 9980/tcp is in use" in err


def test_a_running_stack_is_not_a_port_conflict(tmp_path):
    ctx, _ = _world(tmp_path, busy=(9980,))
    inner = ctx.run.answers
    ctx.run.answers = lambda a: RunResult(0, "synapse-console-1\n") if a[:2] == ["podman", "ps"] else inner(a)
    assert _run(ctx)[0] == 0


def test_missing_models_corpus_ant_login_and_secrets_each_fail_with_a_fix(tmp_path):
    ctx, paths = _world(tmp_path, manifest_rc=1, corpus=False, ant=False)
    (paths.env_file).unlink()
    rc, _, err = _run(ctx)
    assert rc == 1
    assert "FAIL models: missing models/x.onnx -- fix: .venv/bin/python scripts/fetch_models.py" in err
    assert "fix: scripts/seed knowledge" in err and "FAIL ant.login" in err and "FAIL env.file" in err and "synapse init" in err


def test_the_local_profile_needs_no_ant_login(tmp_path):
    ctx, _ = _world(tmp_path, ant=False)
    assert _run(ctx, {"SYNAPSE_MODEL_PROFILE": "local"})[0] == 0


def test_a_remembered_choice_picks_the_overlay(tmp_path):
    ctx, paths = _world(tmp_path)
    (paths.out_dir).mkdir(parents=True, exist_ok=True)
    (paths.out_dir / "choice.STACK_MCP").write_text("1")
    assert preflight.choices(paths, {"STACK_MTLS": "1"})["mcp"] is True
    assert preflight.choices(paths, {"STACK_MTLS": "1"})["quic"] is False  # QUIC is opt in
    assert preflight.choices(paths, {"STACK_MTLS": "1", "STACK_QUIC": "1"})["quic"] is True and preflight.choices(paths, {"STACK_QUIC": "1"})["quic"] is False
    (paths.out_dir / "choice.STACK_QUIC").write_text("1")
    assert preflight.choices(paths, {"STACK_MTLS": "1"})["quic"] is True


def test_quic_mode_without_the_forked_sdk_fails_with_the_fetch_command(tmp_path):
    ctx, _ = _world(tmp_path)
    rc, _, err = _run(ctx, {"STACK_MTLS": "1", "STACK_QUIC": "1"})
    assert rc == 1 and "FAIL quic.forks" in err and "scripts/fetch_forks.sh" in err
    ctx, _ = _world(tmp_path / "default")
    assert "quic.forks" not in _run(ctx, {"STACK_MTLS": "1"})[2]  # the default stack needs no fork


def test_off_macos_there_is_no_vm_to_check(tmp_path):
    ctx, _ = _world(tmp_path)
    ctx.platform = "linux"
    assert _run(ctx)[0] == 0 and not any(c[:3] == ["podman", "machine", "inspect"] for c in ctx.run.calls)
