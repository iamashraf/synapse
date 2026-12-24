"""The local model profile in compose: an overlay behind SYNAPSE_MODEL_PROFILE=local. The model-calling services lose the open
egress network and the ant login; model-relay is their one way out. Parses files and runs stack.sh's compose() with a fake
podman; the merged render uses docker-compose when it is installed. Starts nothing."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from synapse.egress.proxy import Policy

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
OVERLAY = DEPLOY / "compose.local-models.yaml"
STACK = ROOT / "scripts" / "stack.sh"
MODEL_SERVICES = ("agent", "observer", "studio-assistant")
LOGIN = "/home/app/.config/anthropic"


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!override", lambda ld, n: {"!override": ld.construct_sequence(n)})


def overlay() -> dict:
    return yaml.load(OVERLAY.read_text(), Loader=Loader)["services"]


def test_overlay_takes_every_model_service_off_egress_and_mounts_the_local_file():
    o = overlay()
    assert set(o) == {"model-relay", "studio", *MODEL_SERVICES}
    for name in MODEL_SERVICES:
        assert o[name]["networks"] == {"!override": ["offline"]}, name
        env = o[name]["environment"]
        assert env["SYNAPSE_MODEL_PROFILE"] == "local" and env["SYNAPSE_MODEL_RELAY"] == "model-relay", name
        assert "./providers.local.toml:/app/deploy/providers.local.toml:ro" in o[name]["volumes"], name
        assert not any(str(v).split(":")[0].endswith(".config/anthropic") for v in o[name]["volumes"]), name  # no host login
    for name in ("agent", "observer"):  # a named source: compose would hand a source-less entry the old container's login
        assert f"no-ant-login:{LOGIN}:ro" in o[name]["volumes"], name
    studio = o["studio"]  # already offline in compose.yaml: it only needs the profile env and the same file as the agent
    assert studio["environment"]["SYNAPSE_MODEL_PROFILE"] == "local" and "./providers.local.toml:/app/deploy/providers.local.toml:ro" in studio["volumes"]
    assert o["agent"]["environment"]["STT_URL"] == "http://model-relay:8711/v1"
    for name in ("observer", "studio-assistant"):  # both force a tool: their entry's probe record must be readable
        assert "../results/providers:/app/results/providers:ro" in o[name]["volumes"], name
        assert "model-relay" in o[name]["depends_on"], name


def test_the_relay_forwards_only_ollama_chat_and_models_and_whisper():
    r = overlay()["model-relay"]
    assert r["networks"] == ["offline", "egress"] and r["command"] == ["python", "-m", "synapse.egress"]
    p = Policy.from_env(r["environment"])
    assert p.connect == frozenset()
    assert p.http_forwards == {11434: ("host.containers.internal", 11434)}
    assert p.routes == {("POST", "/v1/chat/completions"), ("GET", "/v1/models")}
    assert not any(path.startswith("/api/") for _, path in p.routes)
    assert p.forwards == {8711: ("host.containers.internal", 8711)}  # Whisper only: the MLX speech port is forwarded by compose.tts-mlx-relay.yaml, under STACK_TTS_MLX=1
    for k in ("read_only", "cap_drop", "security_opt"):
        assert k in r


def test_the_base_compose_is_unchanged_by_this_profile():
    text = (DEPLOY / "compose.yaml").read_text()
    assert "model-relay" not in text and "providers.local" not in text and "SYNAPSE_MODEL_PROFILE" not in text


def compose_files(tmp_path, root: str = "/r", **env) -> list[str]:
    body = re.search(r"^compose\(\) \{.*?^\}", STACK.read_text(), re.S | re.M).group(0)
    fake = tmp_path / "podman"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    fake.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k not in ("STACK_MTLS", "STACK_DEMO", "SYNAPSE_MODEL_PROFILE", "STACK_OTEL",
                                                          "STUDIO_USE_ANT_LOGIN", "SYNAPSE_TEST_POSTURE")}
    out = subprocess.run(["bash", "-c", f"ROOT={root} ENV_FILE={root}/.env\n{body}\ncompose up"], env={**e, **env,
                         "PATH": f"{tmp_path}:{os.environ['PATH']}"}, capture_output=True, text=True, check=True).stdout.split()
    return [out[i + 1] for i, a in enumerate(out) if a == "-f"]


def test_stack_layers_the_overlay_last_and_only_for_local(tmp_path):
    assert compose_files(tmp_path) == ["/r/deploy/compose.yaml"]
    assert compose_files(tmp_path, SYNAPSE_MODEL_PROFILE="cloud") == ["/r/deploy/compose.yaml"]
    files = compose_files(tmp_path, SYNAPSE_MODEL_PROFILE="local", STACK_DEMO="1", STACK_OTEL="1")
    assert files[0] == "/r/deploy/compose.yaml" and files[-1] == "/r/deploy/compose.local-models.yaml"


def test_local_with_mtls_layers_the_tls_restore_after_the_profile(tmp_path):
    """The profile file is last and sets a plain speech-to-text URL; under mTLS one more file restores https after it."""
    files = compose_files(tmp_path, SYNAPSE_MODEL_PROFILE="local", STACK_MTLS="1", STACK_DEMO="1")
    assert files[-2:] == ["/r/deploy/compose.local-models.yaml", "/r/deploy/compose.local-models-mtls.yaml"]
    assert "/r/deploy/compose.local-models-mtls.yaml" not in compose_files(tmp_path, SYNAPSE_MODEL_PROFILE="local")
    assert "/r/deploy/compose.local-models-mtls.yaml" not in compose_files(tmp_path, STACK_MTLS="1")


def test_stack_runs_local_with_mtls():
    e = {k: v for k, v in os.environ.items() if k not in ("STACK_MTLS", "STUDIO_USE_ANT_LOGIN", "STACK_CONSOLE_TLS")}
    r = subprocess.run(["sh", str(STACK), "no-such-command"], env={**e, "SYNAPSE_MODEL_PROFILE": "local", "STACK_MTLS": "1"},
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 64 and "usage:" in r.stderr and "nothing started" not in r.stderr  # past the profile checks


@pytest.mark.parametrize("env, msg", [({"SYNAPSE_MODEL_PROFILE": "Local"}, "must be unset, cloud or local"),
                                      ({"SYNAPSE_MODEL_PROFILE": "local", "STUDIO_USE_ANT_LOGIN": "1"}, "mounts no ant login")])
def test_stack_refuses_a_bad_profile_or_a_pair_it_cannot_run(env, msg):
    e = {k: v for k, v in os.environ.items() if k not in ("STACK_MTLS", "STUDIO_USE_ANT_LOGIN")}
    r = subprocess.run(["sh", str(STACK), "status"], env={**e, **env}, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and msg in r.stderr and "nothing started" in r.stderr


def test_recreate_knows_the_overlay_services():
    text = STACK.read_text()
    assert '$([ "${SYNAPSE_MODEL_PROFILE:-cloud}" = local ] && echo compose.local-models.yaml)' in text


COMPOSE_BIN = shutil.which("docker-compose")


@pytest.mark.skipif(COMPOSE_BIN is None, reason="docker-compose is not installed")
@pytest.mark.parametrize("extra", [[], ["compose.demo.yaml"]])
def test_merged_render_has_no_egress_and_no_login_on_any_model_service(tmp_path, extra):
    """compose itself merges the files: the assertion is on what the services would actually get."""
    files = [x for f in ["compose.yaml", *extra, "compose.local-models.yaml"] for x in ("-f", str(DEPLOY / f))]
    env = {**os.environ, "LIVEKIT_API_KEY": "x", "LANGFUSE_PUBLIC_KEY": "x", "SECRETS_DIR": str(tmp_path), "G": str(tmp_path),
           "COMPOSE_PROFILES": ""}
    r = subprocess.run([COMPOSE_BIN, "-p", "synapse-render-test", *files, "--profile", "observer", "--profile", "studio-assistant",
                        "config", "--no-interpolate", "--format", "json"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    svcs = json.loads(r.stdout)["services"]
    for name in MODEL_SERVICES:
        assert list(svcs[name]["networks"]) == ["offline"], name
        targets = {v["target"]: v for v in svcs[name].get("volumes", [])}
        assert not any("anthropic" in str(v.get("source", "")) for v in targets.values()), name
        assert targets["/app/deploy/providers.local.toml"]["read_only"] is True, name
        env = svcs[name]["environment"]
        assert ("SYNAPSE_MODEL_PROFILE=local" in env) if isinstance(env, list) else env["SYNAPSE_MODEL_PROFILE"] == "local", name
    assert next(v for v in svcs["agent"]["volumes"] if v["target"] == LOGIN)["source"] == "no-ant-login"
    assert sorted(svcs["model-relay"]["networks"]) == ["egress", "offline"]
    assert "model-relay" in svcs["agent"]["depends_on"]


def _env(svc: dict) -> dict:
    e = svc.get("environment") or {}
    return dict(x.split("=", 1) for x in e) if isinstance(e, list) else e


@pytest.mark.skipif(COMPOSE_BIN is None, reason="docker-compose is not installed")
def test_merged_local_mtls_render_keeps_every_tls_hop_and_the_offline_network(tmp_path):
    """Base + mTLS + profile + its TLS restore, in stack.sh's order: speech-to-text goes through the relay over mTLS, checked
    for the stt certificate's existing `egress` name; the observer keeps its client certificate and https call-state."""
    files = [x for f in ["compose.yaml", "compose.mtls.yaml", "compose.local-models.yaml", "compose.local-models-mtls.yaml"]
             for x in ("-f", str(DEPLOY / f))]
    env = {**os.environ, "LIVEKIT_API_KEY": "x", "LANGFUSE_PUBLIC_KEY": "x", "SECRETS_DIR": str(tmp_path), "G": str(tmp_path),
           "COMPOSE_PROFILES": ""}
    r = subprocess.run([COMPOSE_BIN, "-p", "synapse-render-test", *files, "--profile", "observer", "config", "--no-interpolate",
                        "--format", "json"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    svcs = json.loads(r.stdout)["services"]
    agent, observer = _env(svcs["agent"]), _env(svcs["observer"])
    assert agent["STT_URL"] == "https://model-relay:8711/v1" and agent["STT_SERVER_NAME"] == "egress"
    assert agent["SYNAPSE_MODEL_PROFILE"] == "local" and agent["CALLSTATE_URL"] == "https://callstate:8803"
    assert agent["LIVEKIT_URL"].startswith("wss://") and agent["LANGFUSE_HOST"].startswith("${STACK_LANGFUSE_HOST-https://")  # nothing else went plain
    assert any(v["target"] == "/run/synapse/tls/client" and v["source"].endswith("live/agent-client") for v in svcs["agent"]["volumes"])
    assert observer["CALLSTATE_URL"] == "https://callstate:8803" and observer["TLS_CLIENT_DIR"] == "/run/synapse/tls/client"
    assert observer["SYNAPSE_MODEL_PROFILE"] == "local"
    targets = {v["target"]: v for v in svcs["observer"]["volumes"]}
    assert targets["/run/synapse/tls/client"]["source"].endswith("live/observer-client") and targets["/run/synapse/tls/client"]["read_only"]
    assert targets[LOGIN]["source"] == "no-ant-login" and targets[LOGIN]["read_only"]
    for name in ("agent", "observer"):
        assert list(svcs[name]["networks"]) == ["offline"], name


@pytest.mark.skipif(COMPOSE_BIN is None, reason="docker-compose is not installed")
def test_the_full_local_stack_render_mounts_no_ant_login_and_nothing_a_recreate_could_refill(tmp_path):
    """Every file stack.sh layers for local + mTLS + demo + QUIC + MCP + console TLS, in its order, every profile on. No service
    binds the host login, and none has a source-less entry (tmpfs, anonymous) at the login folder: on a recreate compose fills
    such an entry with the replaced container's mount there, which is how the cloud login bind survived the switch to local."""
    root = tmp_path / "r"
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").write_text("#!/bin/sh\necho 00\n")  # wt_cert.py's pinned hash, for the QUIC branch
    (root / ".venv" / "bin" / "python").chmod(0o755)
    files = compose_files(tmp_path, root=str(root), SYNAPSE_MODEL_PROFILE="local", STACK_MTLS="1", STACK_DEMO="1",
                          STACK_QUIC="1", STACK_MCP="1", STACK_CONSOLE_TLS="1")
    assert "/deploy/compose.quic.yaml" in " ".join(files) and files[-1].endswith("compose.local-models-mtls.yaml")
    args = [x for f in files for x in ("-f", str(DEPLOY / Path(f).name))]
    env = {**os.environ, "LIVEKIT_API_KEY": "x", "LANGFUSE_PUBLIC_KEY": "x", "SECRETS_DIR": str(tmp_path), "G": str(tmp_path),
           "COMPOSE_PROFILES": ""}
    r = subprocess.run([COMPOSE_BIN, "-p", "synapse-render-test", *args, "--profile", "*", "config", "--no-interpolate",
                        "--format", "json"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    svcs = json.loads(r.stdout)["services"]
    for name, s in svcs.items():
        for v in s.get("volumes", []):
            assert ".config/anthropic" not in str(v.get("source", "")), (name, v)
            if v["target"] == LOGIN:
                assert v["type"] == "volume" and v["source"] == "no-ant-login" and v["read_only"], (name, v)
        assert not any(t.split(":")[0] == LOGIN for t in s.get("tmpfs") or []), name
    assert {"agent", "observer"} <= {n for n, s in svcs.items() if any(v["target"] == LOGIN for v in s.get("volumes", []))}
