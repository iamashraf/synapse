"""Grounding is required: the stack always has ground-relay and the knowledge token, and a plain-http stack is refused before anything starts.
Fake podman, and docker-compose only to render (nothing starts)."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from synapse.egress.proxy import Policy
from synapse.knowledge.ground.config import load_grounding
from tests.test_stack_studio import run as stack_run

REPO = Path(__file__).resolve().parents[1]
DEPLOY = REPO / "deploy"
TEXT = (REPO / "scripts" / "stack.sh").read_text()
COMPOSE_BIN = shutil.which("docker-compose")


def mtls_overlay() -> dict:
    return yaml.safe_load((DEPLOY / "compose.mtls.yaml").read_text())


def base() -> dict:
    return yaml.safe_load((DEPLOY / "compose.yaml").read_text())


def test_there_is_no_flag_and_no_ground_overlay_any_more():
    assert not (DEPLOY / "compose.ground.yaml").exists() and "STACK_GROUND" not in TEXT and "KNOWLEDGE_GROUND_PORT" not in TEXT


def test_the_mtls_overlay_adds_a_forward_only_relay_to_the_providers_host_ports():
    r = mtls_overlay()["services"]["ground-relay"]
    assert r["networks"] == ["offline", "egress"] and r["command"] == ["python", "-m", "synapse.egress"]
    for k in ("read_only", "cap_drop", "security_opt"):
        assert k in r
    p = Policy.from_env(r["environment"])
    assert p.connect == frozenset() and p.forwards == {p: ("host.containers.internal", p) for p in (8720, 8730, 8740)} and not p.routes
    assert r["healthcheck"] == mtls_overlay()["services"]["stt-relay"]["healthcheck"]


def test_a_second_provider_is_one_more_forward_entry():
    two = "8720=host.containers.internal:8720,8721=host.containers.internal:8721"
    assert Policy.from_env({"EGRESS_FORWARD": two}).forwards == {8720: ("host.containers.internal", 8720), 8721: ("host.containers.internal", 8721)}


def test_the_relay_forward_matches_the_port_in_the_grounding_file():
    entry = load_grounding().providers["citetrail"]
    forwards = Policy.from_env(mtls_overlay()["services"]["ground-relay"]["environment"]).forwards
    assert entry.url == f"https://ground-relay:{next(iter(forwards))}"   # the first forward is citetrail's; tests/test_multi_provider_path.py checks every entry


def test_knowledge_gets_the_token_secret_and_waits_for_the_relay():
    k, o = base()["services"]["knowledge"], mtls_overlay()["services"]["knowledge"]
    assert "knowledge_ground_token" in k["secrets"] and "./grounding.toml:/app/deploy/grounding.toml:ro" in k["volumes"]
    assert "environment" not in o or not [x for x in o["environment"] if "GROUND" in x]   # the providers are in deploy/grounding.toml, not the environment
    assert o["depends_on"]["ground-relay"]["condition"] == "service_healthy"
    assert base()["secrets"]["knowledge_ground_token"]["file"].endswith("/knowledge/ground_token")
    holders = [n for n, s in base()["services"].items() if "knowledge_ground_token" in s.get("secrets", [])]
    assert holders == ["knowledge"]
    e = load_grounding().providers["citetrail"]
    assert e.secret_file == "/run/secrets/knowledge_ground_token" and e.server_name == "host.containers.internal"


def test_the_ingest_certificate_is_mounted_read_only_into_knowledge_alone_and_named_in_the_grounding_file():
    target = "/run/synapse/tls/ingest"
    want = f"${{SYNAPSE_PKI_DIR:-../.pki}}/live/knowledge-ingest-client:{target}:ro"   # under .pki: the Podman VM mount list is unchanged
    holders = [n for n, s in mtls_overlay()["services"].items() if any("knowledge-ingest-client" in v for v in s.get("volumes", []))]
    assert holders == ["knowledge"] and want in mtls_overlay()["services"]["knowledge"]["volumes"]
    e = load_grounding().providers["citetrail"]
    assert e.write_tls_dir == target and e.write_tls_dir != mtls_overlay()["services"]["knowledge"]["environment"]["TLS_CLIENT_DIR"]


def test_the_write_token_is_a_second_mounted_secret_held_by_knowledge_alone_and_named_in_the_grounding_file():
    assert "knowledge_ground_write_token" in base()["services"]["knowledge"]["secrets"]
    assert base()["secrets"]["knowledge_ground_write_token"]["file"].endswith("/knowledge/ground_write_token")
    assert [n for n, s in base()["services"].items() if "knowledge_ground_write_token" in s.get("secrets", [])] == ["knowledge"]
    e = load_grounding().providers["citetrail"]
    assert e.write_secret_file == "/run/secrets/knowledge_ground_write_token" and e.write_secret_file != e.secret_file


def test_the_write_token_is_made_0600_never_printed_kept_and_never_the_read_token(tmp_path):
    r, _ = stack_run(tmp_path, call="ensure_knowledge_ground_write_token")
    f = tmp_path / "root" / ".secrets" / "knowledge" / "ground_write_token"
    t = f.read_text().strip()
    assert r.returncode == 0 and re.fullmatch(r"[0-9a-f]{48}", t) and (f.stat().st_mode & 0o777) == 0o600 and t not in r.stdout + r.stderr
    stack_run(tmp_path, call="ensure_knowledge_ground_token")
    assert t != (f.parent / "ground_token").read_text().strip()
    stack_run(tmp_path, call="ensure_knowledge_ground_write_token")
    assert f.read_text().strip() == t


def test_every_place_that_mounts_the_read_token_makes_the_write_token_too():
    for line in TEXT.splitlines():
        if "ensure_knowledge_ground_token" in line and not line.startswith(("ensure_knowledge_ground_token()", "#")):
            assert "ensure_knowledge_ground_write_token" in line or "ensure_knowledge_ground_write_token" in TEXT.splitlines()[TEXT.splitlines().index(line) + 1], line


def test_the_bank_script_runs_in_the_knowledge_container_by_hand_and_is_not_part_of_up():
    fn = re.search(r"^ingest_bank\(\) \{.*?^\}", TEXT, re.DOTALL | re.MULTILINE).group(0)
    # the supersede flag is passed with -e only when the caller's shell sets it (${VAR:+...}): off by default
    assert re.search(r'podman exec (\$\{KNOWLEDGE_SYNC_ALLOW_SUPERSEDE:\+-e KNOWLEDGE_SYNC_ALLOW_SUPERSEDE="\$KNOWLEDGE_SYNC_ALLOW_SUPERSEDE"\} )?"\$P-knowledge-1" python -m synapse\.knowledge\.sync\.bank', fn)
    assert "|| echo" in fn and "running*" in fn
    assert "ingest-bank) ingest_bank ;;" in TEXT
    assert "ingest_bank" not in re.search(r"^ready\(\) \{.*?^\}", TEXT, re.DOTALL | re.MULTILINE).group(0) and "ingest_bank" not in re.search(r"^up\(\) \{.*?^\}", TEXT, re.DOTALL | re.MULTILINE).group(0)


def render(tmp_path, *names):
    args = [x for n in names for x in ("-f", str(DEPLOY / n))]
    env = {**os.environ, "LIVEKIT_API_KEY": "x", "LANGFUSE_PUBLIC_KEY": "x", "SECRETS_DIR": str(tmp_path), "G": str(tmp_path), "COMPOSE_PROFILES": ""}
    r = subprocess.run([COMPOSE_BIN, "-p", "synapse-render-test", *args, "config", "--no-interpolate", "--format", "json"], env=env,
                       capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def _env(svc: dict) -> dict:
    e = svc.get("environment") or {}
    return dict(x.split("=", 1) for x in e) if isinstance(e, list) else e


@pytest.mark.skipif(COMPOSE_BIN is None, reason="docker-compose is not installed")
def test_merged_render_has_the_relay_and_the_nine_knowledge_secrets(tmp_path):
    s = render(tmp_path, "compose.yaml", "compose.mtls.yaml")["services"]
    k = s["knowledge"]
    assert _env(k)["TLS_CLIENT_DIR"] == "/run/synapse/tls/client" and not [x for x in _env(k) if "GROUND" in x]
    assert [x["source"] for x in k["secrets"]] == ["knowledge_read_token", "knowledge_write_token", "langfuse_secret_key", "knowledge_ground_token", "knowledge_ground_write_token",
                                           "knowledge_citemind_token", "knowledge_citemind_write_token", "knowledge_citesearch_token", "knowledge_citesearch_write_token"]
    assert {t["target"] for t in k["volumes"]} >= {"/run/synapse/tls/client", "/run/synapse/tls/server", "/app/deploy/grounding.toml"}
    assert list(k["networks"]) == ["offline"] and sorted(s["ground-relay"]["networks"]) == ["egress", "offline"]
    assert k["depends_on"]["ground-relay"]["condition"] == "service_healthy" and "callstate" in k["depends_on"]


@pytest.mark.usefixtures("operator_shell")
def test_status_lists_the_relay_with_the_mtls_stack_only(tmp_path):
    from tests.test_stack_setup_cmds import make_root, run
    root, env, _ = make_root(tmp_path)
    def rows(out):
        return [line.split()[0] for line in out.splitlines() if line.split()]
    assert "ground-relay" in rows(run(root, env, "status", STACK_MTLS="1").stdout)
    assert "ground-relay" not in rows(run(root, env, "status").stdout)


def test_the_token_is_always_made_0600_never_printed_and_kept(tmp_path):
    r, _ = stack_run(tmp_path, call="ensure_knowledge_ground_token")
    f = tmp_path / "root" / ".secrets" / "knowledge" / "ground_token"
    t = f.read_text().strip()
    assert r.returncode == 0 and re.fullmatch(r"[0-9a-f]{48}", t) and (f.stat().st_mode & 0o777) == 0o600 and f.parent.stat().st_mode & 0o777 == 0o700
    assert t not in r.stdout + r.stderr
    stack_run(tmp_path, call="ensure_knowledge_ground_token")
    assert f.read_text().strip() == t


def check(tmp_path, python_body: str | None, **env):
    """stack.sh's own ground_check against a root whose .venv python is a stub (or the real tree's, when python_body is None)."""
    fn = re.search(r"^ground_check\(\) \{.*?^\}", TEXT, re.DOTALL | re.MULTILINE).group(0)
    root = tmp_path / "root"
    if python_body is None:
        root = REPO
    else:
        (root / ".venv" / "bin").mkdir(parents=True)
        py = root / ".venv" / "bin" / "python"
        py.write_text(f"#!/bin/sh\n{python_body}\n")
        py.chmod(0o755)
    base_env = {k: v for k, v in os.environ.items() if not k.startswith("STACK_") and k != "KNOWLEDGE_CORPUS_DIR"}
    return subprocess.run(["sh", "-c", f'set -eu\nROOT="{root}"\nOUT="{tmp_path}/out"\n{fn}\nground_check\necho started'],
                          capture_output=True, text=True, env=base_env | env, check=False)


def test_a_plain_http_stack_is_refused_before_anything_starts(tmp_path):
    r = check(tmp_path, "exit 0")
    assert r.returncode == 1 and "STACK_MTLS=1" in r.stderr and "nothing started" in r.stderr and "started" not in r.stdout
    assert check(tmp_path / "zero", "exit 0", STACK_MTLS="0").returncode == 1


def test_a_usable_grounding_file_passes_and_the_bank_folder_exists_for_the_mount(tmp_path):
    r = check(tmp_path, "exit 0", STACK_MTLS="1")
    assert r.returncode == 0 and r.stdout == "started\n" and (tmp_path / "out" / "knowledge" / "docs").is_dir()


def test_an_unusable_grounding_file_is_refused_with_its_own_message(tmp_path):
    r = check(tmp_path, "echo 'grounding.toml: cannot read the file' >&2; exit 1", STACK_MTLS="1")
    assert r.returncode == 1 and "cannot read the file" in r.stderr and "grounding.toml is not usable" in r.stderr and "started" not in r.stdout


def test_the_shipped_grounding_file_passes_the_real_check(tmp_path):
    assert check(tmp_path, None, STACK_MTLS="1", KNOWLEDGE_CORPUS_DIR=str(tmp_path / "docs")).returncode == 0


@pytest.mark.usefixtures("operator_shell")
def test_up_without_mtls_is_refused_before_anything_starts(tmp_path):
    from tests.test_stack_setup_cmds import make_root, run
    root, env, log = make_root(tmp_path)
    r = run(root, env, "up")
    assert r.returncode == 1 and "STACK_MTLS=1" in r.stderr and "nothing started" in r.stderr
    assert not log.exists()


@pytest.mark.usefixtures("operator_shell")
def test_recreate_of_knowledge_runs_the_ground_check(tmp_path):
    from tests.test_stack_setup_cmds import make_root, run
    root, env, log = make_root(tmp_path)
    r = run(root, env, "recreate", "knowledge")
    assert r.returncode == 1 and "STACK_MTLS=1" in r.stderr and "nothing started" in r.stderr
    assert not log.exists()
    assert run(root, env, "recreate", "knowledge", STACK_MTLS="1").returncode == 0
    assert "--force-recreate knowledge" in log.read_text()
    log.unlink()
    assert run(root, env, "recreate", "callstate").returncode == 0   # the check is for knowledge only
    assert "--force-recreate callstate" in log.read_text()


@pytest.mark.usefixtures("operator_shell")
@pytest.mark.parametrize("cmd", [("ensure-secrets",), ("logs",)])
def test_every_path_that_runs_compose_makes_the_token(tmp_path, cmd):
    """The real script against a temp root and a fake podman: the token exists, mode 600, never printed."""
    from tests.test_stack_setup_cmds import make_root, run
    root, env, _ = make_root(tmp_path)
    tok = root / ".secrets" / "knowledge" / "ground_token"
    r = run(root, env, *cmd, STACK_CONFIRM_DESTROY="1")
    assert r.returncode == 0, r.stderr
    assert (tok.stat().st_mode & 0o777) == 0o600 and tok.read_text().strip() not in r.stdout + r.stderr
