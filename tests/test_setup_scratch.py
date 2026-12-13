"""scripts/scratch_reset: the dry-run list, the refusal paths and what a confirmed run removes, with a fake podman."""
import subprocess
from pathlib import Path

import pytest

from synapse.setup import cli, compose, scratch
from synapse.setup.ctx import RunResult
from tests.setup_helpers import FakeRunner, make_ctx

ROOT = Path(__file__).resolve().parents[1]
ALL = [f"synapse_{v}" for v in compose.volume_names(ROOT) if not v.startswith("langfuse_")]
LF = [f"synapse_{v}" for v in compose.volume_names(ROOT) if v.startswith("langfuse_")]
# credentials and the voiceprint pair that name rows in the wiped volumes; scripts/seed and stack.sh up make them again
SEEDED = (".secrets/seed/console.env", ".secrets/seed/console-bootstrap/bootstrap.env", ".secrets/seed/bank/bank.env",
          ".secrets/demo/seed-callers.env", ".secrets/demo/voiceprint/voiceprints.sealed", ".secrets/demo/voiceprint-key/key")
SEEDED_DIRS = (".secrets/seed", ".secrets/demo/seed-callers.env", ".secrets/demo/voiceprint", ".secrets/demo/voiceprint-key")
KEPT_SECRETS = (".secrets/demo/dob_pepper", ".secrets/demo/customer_peer_token", ".secrets/langfuse/salt", ".secrets/callstate/pg_password")
KEPT_HOST = ("results/audit.jsonl", "results/session-live-requests.log", "data/console/console.sqlite3")


def _world(tmp_path, existing=ALL + LF, down_rc=0, rm_fail=()):
    (tmp_path / "deploy").symlink_to(ROOT / "deploy")

    def answer(argv):
        if argv[:3] == ["podman", "volume", "ls"]:
            return RunResult(0, "\n".join(existing) + "\n")
        if argv[:3] == ["podman", "volume", "rm"]:
            return RunResult(1 if argv[3] in rm_fail else 0, "")
        if argv[0] == "sh":
            return RunResult(down_rc, "")
        return RunResult(0, "other / agent\n")
    r = FakeRunner(answer)
    ctx, paths = make_ctx(tmp_path, r)
    for d in ("results/stack/callstate", "results/stack/memory", "results/stack/knowledge/docs", "results/stack/connectors", "results/demo-out",
              ".secrets/audit", ".pki/ca", "models"):
        (tmp_path / d).mkdir(parents=True)
    for f in ("results/stack/callstate/audit.jsonl", "results/stack/stt.log", "results/stack/stt.pid", "results/stack/staff_token",
              "results/stack/choice.STACK_QUIC", "results/stack/choice.SYNAPSE_MODEL_PROFILE",
              "results/stack/connectors/connectors.json", ".env", ".secrets/audit/k0001.key", ".pki/ca/ca.key", "models/m.onnx", ".secrets/demo/demo-roster.md",
              *SEEDED, *KEPT_SECRETS, *KEPT_HOST):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    paths.ant_dir.mkdir(parents=True)
    (paths.ant_dir / "login").write_text("x")
    return ctx, r, paths


def _kept(tmp_path, paths):
    for f in (*KEPT_SECRETS, *KEPT_HOST, ".env", ".secrets/audit/k0001.key", ".pki/ca/ca.key", "models/m.onnx", "results/stack/staff_token",
              "results/stack/connectors/connectors.json", "results/demo-out"):
        assert (tmp_path / f).exists(), f
    assert (paths.ant_dir / "login").exists()


def _rm(r):
    return [c[3] for c in r.calls if c[:3] == ["podman", "volume", "rm"]]


def test_the_list_covers_every_app_volume_the_old_script_missed():
    assert {"synapse_crm-data", "synapse_delivery-data", "synapse_no-ant-login", "synapse_callstate_pg_data", "synapse_studio-audit"} <= set(ALL)
    assert not any("langfuse" in v for v in ALL) and "cs_data" not in " ".join(ALL)


def test_dry_run_prints_the_exact_list_and_changes_nothing(tmp_path):
    ctx, r, paths = _world(tmp_path)
    assert cli.main(["scratch-reset", "--dry-run"], ctx) == 3
    out = ctx.out.getvalue()
    for v in ALL:
        assert f"  {v}\n" in out
    assert not any(v in out for v in LF)
    assert "results/stack/callstate\n" in out and "results/stack/stt.log\n" in out and ".secrets/demo/demo-roster.md\n" in out
    for d in SEEDED_DIRS:
        assert f"  {d}\n" in out, d
    for f in ("results/audit.jsonl", "results/session-live-requests.log", "data/console"):
        assert f in out.split("host state to remove:")[1].split("kept:", 1)[1], f
    assert _rm(r) == [] and [c[0] for c in r.calls] == ["podman"]
    assert (tmp_path / "results/stack/callstate/audit.jsonl").exists()


def test_dry_run_on_an_empty_machine_exits_0(tmp_path):
    ctx, r, _ = _world(tmp_path, existing=[])
    import shutil
    for d in ("callstate", "memory", "knowledge"):
        shutil.rmtree(tmp_path / "results/stack" / d)
    for f in ("stt.log", "stt.pid", "choice.STACK_QUIC", "choice.SYNAPSE_MODEL_PROFILE"):
        (tmp_path / "results/stack" / f).unlink()
    (tmp_path / ".secrets/demo/demo-roster.md").unlink()
    for d in SEEDED_DIRS:
        shutil.rmtree(tmp_path / d) if (tmp_path / d).is_dir() else (tmp_path / d).unlink()
    assert cli.main(["scratch-reset", "--dry-run"], ctx) == 0


@pytest.mark.parametrize("argv", [[], ["--confirm", "yes"], ["--confirm", "WIPE-ALL-TENANTS"], ["--langfuse"], ["--langfuse", "--confirm", "scratch-reset"]])
def test_without_the_typed_phrase_nothing_changes(tmp_path, argv):
    ctx, r, paths = _world(tmp_path)
    assert cli.main(["scratch-reset", *argv], ctx) == 2
    assert _rm(r) == [] and all(c[0] == "podman" for c in r.calls)
    assert (tmp_path / "results/stack/callstate/audit.jsonl").exists()


def test_confirmed_run_removes_app_state_and_keeps_infra_and_langfuse(tmp_path):
    ctx, r, paths = _world(tmp_path)
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 0
    assert sorted(_rm(r)) == sorted(ALL)
    down = [c for c in r.calls if c[0] == "sh"]
    assert down == [["sh", str(tmp_path / "scripts/stack.sh"), "down"]]
    for gone in ("results/stack/callstate", "results/stack/memory", "results/stack/knowledge", "results/stack/stt.log", "results/stack/stt.pid", ".secrets/demo/demo-roster.md",
                 "results/stack/choice.STACK_QUIC", "results/stack/choice.SYNAPSE_MODEL_PROFILE", *SEEDED_DIRS):
        assert not (tmp_path / gone).exists(), gone
    _kept(tmp_path, paths)
    assert not any("prune" in " ".join(c) or "--volumes" in c for c in r.calls)


def test_a_voiceprint_key_without_its_store_goes_too(tmp_path):
    ctx, r, paths = _world(tmp_path)
    (tmp_path / ".secrets/demo/voiceprint/voiceprints.sealed").unlink()
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 0
    assert not (tmp_path / ".secrets/demo/voiceprint-key").exists() and not (tmp_path / ".secrets/demo/voiceprint").exists()
    _kept(tmp_path, paths)


def test_down_runs_with_the_confirm_variable_and_a_failed_down_deletes_nothing(tmp_path):
    ctx, r, _ = _world(tmp_path, down_rc=1)
    seen = {}
    ctx.run = lambda argv, env=None, tty=False: (seen.update(env or {}), r(argv, env=env, tty=tty))[1]
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 1
    assert seen.get("STACK_CONFIRM_DESTROY") == "1" and _rm(r) == [] and (tmp_path / "results/stack/callstate").exists()


def test_langfuse_needs_its_own_phrase_warns_and_lists_tenants(tmp_path):
    ctx, r, paths = _world(tmp_path)
    (tmp_path / ".secrets/langfuse").mkdir(exist_ok=True)
    (tmp_path / ".secrets/langfuse/postgres_password").write_text("pw")
    assert cli.main(["scratch-reset", "--langfuse", "--confirm", "WIPE-ALL-TENANTS"], ctx) == 0
    assert sorted(_rm(r)) == sorted(ALL + LF)
    out = ctx.out.getvalue()
    assert "WARNING" in out and "other / agent" in out
    _kept(tmp_path, paths)
    assert (tmp_path / ".secrets/langfuse/postgres_password").exists()


def test_podman_not_answering_changes_nothing(tmp_path):
    ctx, r, _ = _world(tmp_path)
    r.answers = lambda argv: RunResult(1, "")
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 2
    assert (tmp_path / "results/stack/callstate").exists() and _rm(r) == []


def test_a_symlink_out_of_the_repo_is_refused_and_never_followed(tmp_path):
    ctx, r, _ = _world(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    import shutil
    shutil.rmtree(tmp_path / "results/stack/memory")
    (tmp_path / "results/stack/memory").symlink_to(outside)
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 2
    assert (outside / "keep").exists() and _rm(r) == []


def test_a_failed_volume_removal_is_reported_and_the_rest_goes_on(tmp_path):
    ctx, r, _ = _world(tmp_path, rm_fail={"synapse_crm-data"})
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 1
    assert "could not remove volume synapse_crm-data" in ctx.err.getvalue()
    assert sorted(_rm(r)) == sorted(ALL) and not (tmp_path / "results/stack/callstate").exists()


def test_absent_volumes_are_listed_absent_and_not_removed(tmp_path):
    ctx, r, _ = _world(tmp_path, existing=["synapse_callstate_state", "other_volume"])
    assert cli.main(["scratch-reset", "--confirm", "scratch-reset"], ctx) == 0
    assert _rm(r) == ["synapse_callstate_state"] and "synapse_crm-data  (absent)" in ctx.out.getvalue()


@pytest.mark.parametrize("script", ["preflight", "scratch_reset"])
def test_the_wrapper_scripts_reach_their_subcommand(script):
    r = subprocess.run([str(ROOT / "scripts" / script), "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "usage:" in r.stdout
