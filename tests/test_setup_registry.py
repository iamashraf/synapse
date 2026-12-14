import re
import sys
from pathlib import Path

import pytest

from synapse.setup.ctx import Ctx, RunResult
from synapse.setup.paths import Paths
from synapse.setup.registry import ENV_KEYS, LF_REGENERABLE, REGISTRY, by_name
from tests.setup_helpers import FakeRunner, assert_no_leak, make_ctx, seed_secrets

REPO = Path(__file__).resolve().parents[1]
STACK = (REPO / "scripts/stack.sh").read_text()
COMPOSE = (REPO / "deploy/compose.yaml").read_text()


def test_paths_ignore_the_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    p = Paths.from_env({})
    assert p.root == REPO
    assert p.pki_dir == REPO / ".pki"
    assert p.out_dir == REPO / "results/stack"
    assert p.watcher_pidfile == p.out_dir / "pki-watch.pid"
    q = Paths.from_env({"SYNAPSE_ROOT": str(tmp_path), "SYNAPSE_PKI_DIR": str(tmp_path / "k")})
    assert q.root == tmp_path and q.pki_dir == tmp_path / "k"
    assert q.roster == tmp_path / ".secrets/demo/demo-roster.md"


def test_registry_names_are_unique_and_data_tied_rows_carry_a_refusal():
    names = [c.name for c in REGISTRY]
    assert len(names) == len(set(names))
    tied = [c for c in REGISTRY if c.safety == "data-tied"]
    assert len(tied) == 11  # callstate-pg: its password is stored in the database too; grafana-admin-password: read at first start only
    assert all(c.refusal for c in tied)
    with pytest.raises(KeyError):
        by_name("nope")


def test_env_keys_match_stack_sh():
    lf = re.search(r'^LF_KEYS="([^"]*)"', STACK, re.M).group(1).split()
    assert ENV_KEYS == ("LIVEKIT_API_KEY", *lf)


def test_regenerable_matches_stack_sh():
    line = next(l for l in STACK.splitlines() if l.startswith("lf_regenerable()"))
    assert LF_REGENERABLE == set(re.findall(r"LANGFUSE_\w+(?=[ )|])", line.split("case")[1].split(";;")[0]))


def test_every_consumer_is_a_compose_service():
    for c in REGISTRY:
        for s in c.consumers:
            assert re.search(rf"^  {re.escape(s)}:", COMPOSE, re.M), (c.name, s)


def test_file_locations_match_compose_secrets():
    files = [c for c in REGISTRY if c.kind == "file" and c.name not in ("dob-pepper", "viewer-password")]
    assert len(files) == 21
    for c in files:
        rest = c.location.removeprefix(".secrets/")
        assert f"../{c.location}" in COMPOSE or f"${{SECRETS_DIR:-../.secrets}}/{rest}" in COMPOSE, c.name


def test_registry_file_rows_match_stack_sh_secret_files():
    pairs = re.search(r'^SECRET_FILES="([^"]*)"', STACK, re.M).group(1).split()
    in_stack = {f".secrets/{p.split('=', 1)[1]}" for p in pairs}
    in_registry = {c.location for c in REGISTRY if c.kind == "file" and c.location.startswith((".secrets/langfuse/", ".secrets/livekit/", ".secrets/callstate/", ".secrets/memory/", ".secrets/grafana/", ".secrets/otel/"))}
    assert in_registry == in_stack


def test_fake_runner_and_ctx_helpers(tmp_path):
    ctx, paths = make_ctx(tmp_path)
    assert isinstance(ctx, Ctx) and ctx.platform == sys.platform
    assert paths.root == tmp_path and ctx.paths is paths
    assert make_ctx(tmp_path, platform="linux")[0].platform == "linux"
    fr = FakeRunner({"echo": RunResult(0, "hi")})
    assert fr(["echo", "x"]).stdout == "hi" and fr.calls == [["echo", "x"]]
    vals = seed_secrets(paths)
    assert vals and (paths.secrets_dir / "studio/token").stat().st_mode & 0o777 == 0o600
    assert_no_leak("clean", vals)
    with pytest.raises(AssertionError):
        assert_no_leak(f"oops {next(iter(vals))}", vals)


def test_paths_resolve_a_relative_synapse_root(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert Paths.from_env({"SYNAPSE_ROOT": "."}).root == tmp_path.resolve()
