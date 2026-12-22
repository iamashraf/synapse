"""STACK_GROUND=1: knowledge reaches a host-native grounding provider over mutual TLS through ground-relay. Opt in; with the flag off
nothing changes. Fake podman, and docker-compose only to render (nothing starts)."""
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
from tests.test_stack_tts_mlx import compose_call, files

REPO = Path(__file__).resolve().parents[1]
DEPLOY = REPO / "deploy"
TEXT = (REPO / "scripts" / "stack.sh").read_text()
OVERLAY = DEPLOY / "compose.ground.yaml"
GROUND = "/r/deploy/compose.ground.yaml"
COMPOSE_BIN = shutil.which("docker-compose")


def overlay() -> dict:
    return yaml.safe_load(OVERLAY.read_text())


def test_off_by_default_and_without_mtls_no_overlay(tmp_path):
    assert files(compose_call(tmp_path, {})[1]) == ["/r/deploy/compose.yaml"]
    assert GROUND not in files(compose_call(tmp_path, {"STACK_MTLS": "1"})[1])
    assert GROUND not in files(compose_call(tmp_path, {"STACK_GROUND": "1"})[1])  # remember_choices refuses this before compose


@pytest.mark.parametrize("extra", [{}, {"STACK_DEMO": "1", "STACK_MCP": "1"}, {"SYNAPSE_MODEL_PROFILE": "local", "STACK_TTS_MLX": "1"}],
                         ids=["plain", "demo+mcp", "local+tts"])
def test_the_flag_layers_the_overlay_after_the_mtls_file(tmp_path, extra):
    fs = files(compose_call(tmp_path, {"STACK_GROUND": "1", "STACK_MTLS": "1", **extra})[1])
    assert fs.index("/r/deploy/compose.mtls.yaml") < fs.index(GROUND)


def remember(tmp_path, cmd, **env):
    base = {k: v for k, v in os.environ.items() if not k.startswith("STACK_") and k != "STUDIO_USE_ANT_LOGIN"}
    fn = re.search(r"^remember_choices\(\) \{.*?^\}", TEXT, re.DOTALL | re.MULTILINE).group(0)
    return subprocess.run(["sh", "-c", f'set -eu\nOUT={tmp_path}\n{fn}\nremember_choices {cmd}\necho "${{STACK_GROUND-unset}}"'],
                          env={**base, **env}, capture_output=True, text=True, check=False)


def test_the_flag_is_strict_remembered_and_needs_mtls(tmp_path):
    assert remember(tmp_path, "up", STACK_MTLS="1").stdout == "unset\n" and not (tmp_path / "choice.STACK_GROUND").exists()
    assert remember(tmp_path, "up", STACK_GROUND="true", STACK_MTLS="1").returncode == 1
    alone = remember(tmp_path / "alone", "up", STACK_GROUND="1")
    assert alone.returncode == 1 and "STACK_MTLS=1" in alone.stderr
    assert remember(tmp_path, "up", STACK_GROUND="1", STACK_MTLS="1").stdout == "1\n"
    assert remember(tmp_path, "up", STACK_MTLS="1").stdout == "1\n"  # a recreate from a bare shell keeps it
    assert remember(tmp_path, "up", STACK_GROUND="0", STACK_MTLS="1").stdout == "0\n" and remember(tmp_path, "up", STACK_MTLS="1").stdout == "0\n"


def test_the_token_is_made_only_with_the_flag_0600_never_printed_and_kept(tmp_path, monkeypatch):
    r, _ = stack_run(tmp_path, call="ensure_knowledge_ground_token")
    f = tmp_path / "root" / ".secrets" / "knowledge" / "ground_token"
    assert r.returncode == 0 and not f.exists()
    monkeypatch.setenv("STACK_GROUND", "1")
    r, _ = stack_run(tmp_path, call="ensure_knowledge_ground_token")
    t = f.read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{48}", t) and (f.stat().st_mode & 0o777) == 0o600 and f.parent.stat().st_mode & 0o777 == 0o700
    assert t not in r.stdout + r.stderr
    stack_run(tmp_path, call="ensure_knowledge_ground_token")
    assert f.read_text().strip() == t


def test_the_overlay_adds_a_forward_only_relay_to_one_host_port():
    o = overlay()["services"]
    assert set(o) == {"ground-relay", "knowledge"}
    r = o["ground-relay"]
    assert r["networks"] == ["offline", "egress"] and r["command"] == ["python", "-m", "synapse.egress"]
    for k in ("read_only", "cap_drop", "security_opt"):
        assert k in r
    p = Policy.from_env({k: v.replace("${KNOWLEDGE_GROUND_PORT:-8720}", "8720") for k, v in r["environment"].items()})
    assert p.connect == frozenset() and p.forwards == {8720: ("host.containers.internal", 8720)} and not p.routes


def test_knowledge_gets_the_token_secret_and_the_grounding_file_names_the_url_and_the_certificate_name():
    k = overlay()["services"]["knowledge"]
    assert "environment" not in k   # no KNOWLEDGE_GROUND_* variable: the providers are in deploy/grounding.toml
    e = load_grounding().providers["citetrail"]
    assert e.url.startswith("https://ground-relay:8720") and e.secret_file == "/run/secrets/knowledge_ground_token"
    assert e.server_name == "host.containers.internal"  # on the ground-provider certificate; the URL host ground-relay is not
    base = yaml.safe_load((DEPLOY / "compose.yaml").read_text())
    assert "./grounding.toml:/app/deploy/grounding.toml:ro" in base["services"]["knowledge"]["volumes"]
    assert k["secrets"] == ["knowledge_ground_token"]  # compose appends: the render test shows all four
    assert overlay()["secrets"]["knowledge_ground_token"]["file"].endswith("/knowledge/ground_token")
    assert "ground-relay" in k["depends_on"] and "knowledge_ground_token" not in base["secrets"]  # the base file never names it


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
def test_merged_render_flag_on_and_off(tmp_path):
    off = render(tmp_path, "compose.yaml", "compose.mtls.yaml")["services"]
    on = render(tmp_path, "compose.yaml", "compose.mtls.yaml", "compose.ground.yaml")["services"]
    assert "ground-relay" not in off and not [k for k in _env(off["knowledge"]) if "GROUND" in k]
    assert {n: s for n, s in on.items() if n not in ("ground-relay", "knowledge")} == {n: s for n, s in off.items() if n != "knowledge"}
    k = on["knowledge"]
    assert _env(k)["TLS_CLIENT_DIR"] == "/run/synapse/tls/client" and not [x for x in _env(k) if "GROUND" in x]
    assert [s["source"] for s in k["secrets"]] == ["knowledge_read_token", "knowledge_write_token", "langfuse_secret_key", "knowledge_ground_token"]
    assert {t["target"] for t in k["volumes"]} >= {"/run/synapse/tls/client", "/run/synapse/tls/server"}
    assert list(k["networks"]) == ["offline"] and sorted(on["ground-relay"]["networks"]) == ["egress", "offline"]
    assert k["depends_on"]["ground-relay"]["condition"] == "service_healthy" and "callstate" in k["depends_on"]


def test_status_lists_the_relay_only_when_it_can_exist(tmp_path):
    line = next(l for l in TEXT.splitlines() if l.endswith('SERVICES="$SERVICES ground-relay"'))  # the script's own line, run under each flag pair
    def listed(**env):
        e = {k: v for k, v in os.environ.items() if not k.startswith("STACK_")} | env
        return "ground-relay" in subprocess.run(["sh", "-c", f'SERVICES=a\n{line}\necho $SERVICES'], capture_output=True, text=True, env=e, check=True).stdout
    assert listed(STACK_GROUND="1", STACK_MTLS="1") and not listed(STACK_GROUND="1") and not listed(STACK_MTLS="1") and not listed()


@pytest.mark.usefixtures("operator_shell")
@pytest.mark.parametrize("cmd", [("ensure-secrets",), ("logs",)])
def test_every_path_that_runs_compose_makes_the_token_only_with_the_flag(tmp_path, cmd):
    """The real script against a temp root and a fake podman: the token exists, mode 600, never printed, only under the flag."""
    from tests.test_stack_setup_cmds import make_root, run
    root, env, _ = make_root(tmp_path)
    tok = root / ".secrets" / "knowledge" / "ground_token"
    off = run(root, env, *cmd, STACK_CONFIRM_DESTROY="1")
    assert off.returncode == 0, off.stderr
    assert not tok.exists()
    on = run(root, env, *cmd, STACK_CONFIRM_DESTROY="1", STACK_GROUND="1", STACK_MTLS="1")
    assert on.returncode == 0, on.stderr
    assert (tok.stat().st_mode & 0o777) == 0o600 and tok.read_text().strip() not in on.stdout + on.stderr
