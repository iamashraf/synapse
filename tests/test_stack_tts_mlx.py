"""STACK_TTS_MLX=1: speech from a second host-native mlx_audio process (Kokoro on Metal, port 8713). Opt in; the default path and the
`tts` container are untouched. Fake podman and no servers: only the flag, the compose layering and the script text are checked."""
import os
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "scripts" / "stack.sh").read_text()
FNS = TEXT[TEXT.index("compose() {"):TEXT.index("demo_banner()")]
OVERLAY = REPO / "deploy" / "compose.tts-mlx.yaml"
MODEL = "mlx-community/Kokoro-82M-bf16"


def compose_call(tmp_path, env):
    """Runs stack.sh's own compose() against a fake podman; returns the words podman got and the TTS_MLX_URL it saw."""
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "podman.log"
    (b / "podman").write_text(f'#!/bin/sh\necho "url=[${{TTS_MLX_URL-UNSET}}] $*" >> "{log}"\necho "${{TTS_MLX_SERVER_NAME-UNSET}}" > "{tmp_path}/name"\n')
    (b / "podman").chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STACK_", "SYNAPSE_", "TTS_"))}
    e |= {"PATH": f"{b}:{os.environ['PATH']}", **env}
    script = f'ROOT="/r"\nOUT="/r/results/stack"\nENV_FILE="/r/.env"\nmkdir -p "$OUT" 2>/dev/null\n{FNS}\ncompose up -d\n'
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=e)
    assert r.returncode == 0, r.stderr
    # the compose call; compose() also reads synapse-app's revision label (podman image inspect) first
    url, rest = log.read_text().strip().splitlines()[-1].split(" ", 1)
    return url, rest.split()


def files(args):
    return [args[i + 1] for i, a in enumerate(args) if a == "-f"]


def test_off_by_default_no_overlay_and_no_url(tmp_path):
    url, args = compose_call(tmp_path, {})
    assert url == "url=[UNSET]" and "/r/deploy/compose.tts-mlx.yaml" not in files(args)


@pytest.mark.parametrize("env,want", [
    ({}, "http://host.containers.internal:8713/v1"),
    ({"STACK_MTLS": "1"}, "https://host.containers.internal:8713/v1"),
    ({"SYNAPSE_MODEL_PROFILE": "local"}, "http://model-relay:8713/v1"),
    ({"SYNAPSE_MODEL_PROFILE": "local", "STACK_MTLS": "1"}, "https://model-relay:8713/v1"),  # serve_tts is TLS: the relay is plain TCP, TLS runs through it
], ids=["plain", "mtls", "local-models", "local-models-mtls"])
def test_the_flag_layers_the_overlay_last_and_points_the_agent_at_the_host(tmp_path, env, want):
    url, args = compose_call(tmp_path, {"STACK_TTS_MLX": "1", **env})
    fs = files(args)
    assert fs[0] == "/r/deploy/compose.yaml" and fs[-1] == "/r/deploy/compose.tts-mlx.yaml", fs  # the last file wins: it overrides the mtls TTS_URL
    assert url == f"url=[{want}]"


@pytest.mark.parametrize("env,want", [
    ({}, "UNSET"), ({"STACK_MTLS": "1"}, "UNSET"), ({"SYNAPSE_MODEL_PROFILE": "local"}, "UNSET"),
    ({"SYNAPSE_MODEL_PROFILE": "local", "STACK_MTLS": "1"}, "egress"),  # the relay's name is not on the stt-server certificate; `egress` is
], ids=["plain", "mtls", "local-models", "local-models-mtls"])
def test_only_the_relayed_tls_hop_checks_the_certificate_for_egress(tmp_path, env, want):
    compose_call(tmp_path, {"STACK_TTS_MLX": "1", **env})
    assert (tmp_path / "name").read_text().strip() == want


def test_the_flag_is_strict(tmp_path):
    for bad in ("2", "true", "yes"):
        r = subprocess.run(["sh", str(REPO / "scripts" / "stack.sh"), "status"], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "STACK_TTS_MLX": bad})
        assert r.returncode == 1 and "STACK_TTS_MLX must be unset, 0 or 1" in r.stderr and "nothing started" in r.stderr


def test_the_script_parses():
    assert subprocess.run(["sh", "-n", str(REPO / "scripts" / "stack.sh")]).returncode == 0


def test_up_starts_warms_both_voices_and_down_stops_it():
    assert '--port 8713' in TEXT and "synapse.tls.serve_tts --folder" in TEXT
    assert 'PIDFILE_TTS="$OUT/tts-mlx.pid"' in TEXT
    assert "af_heart" in TEXT and "am_liam" in TEXT and 'TTS_MLX_MODEL="${TTS_MLX_MODEL:-' + MODEL + '}"' in TEXT
    # down stops it whatever the flag says, so unsetting the flag and running down is the rollback's clean-up
    down = TEXT[TEXT.index("\ndown() {"):TEXT.index("\nreset() {")] if "\nreset() {" in TEXT else TEXT[TEXT.index("\ndown() {"):]
    assert "tts_mlx_pid" in down and 'rm -f "$PIDFILE_TTS"' in down


def test_the_default_up_path_does_not_start_it():
    up = TEXT[TEXT.index("\nup() {"):TEXT.index("# Langfuse has no headless way")]
    assert '[ "${STACK_TTS_MLX:-0}" = 1 ]' in up
    assert up.index("\n  warm_stt\n") < up.index("\n    warm_tts_mlx\n") < up.index("compose up -d $up_flags")


def test_the_overlay_sets_only_the_agents_speech_settings():
    d = yaml.safe_load(OVERLAY.read_text())
    assert list(d["services"]) == ["agent"]
    e = d["services"]["agent"]["environment"]
    assert set(e) == {"TTS_URL", "TTS_SERVER_NAME", "TTS_MODEL", "TTS_MODEL_REV", "TTS_HEALTH_PATH"}
    assert e["TTS_MODEL"] == MODEL and e["TTS_HEALTH_PATH"] == "/v1/models" and "TTS_MLX_URL" in e["TTS_URL"]
    assert e["TTS_MODEL_REV"] != "1"  # the cache of ONNX audio is never mixed with MLX audio


def relay_forwards(d):
    from synapse.egress.proxy import Policy
    return Policy.from_env(d["model-relay"]["environment"]).forwards


def test_the_relay_forwards_the_speech_port_only_through_the_flags_overlay():
    from tests.test_local_models_compose import overlay  # the file has `!override` tags that plain safe_load refuses
    assert 8713 not in relay_forwards(overlay())  # the local profile alone opens no hole to the MLX port
    extra = yaml.safe_load((REPO / "deploy" / "compose.tts-mlx-relay.yaml").read_text())["services"]
    assert list(extra) == ["model-relay"]
    assert relay_forwards(extra) == {8711: ("host.containers.internal", 8711), 8713: ("host.containers.internal", 8713)}


@pytest.mark.parametrize("env,relay", [
    ({"STACK_TTS_MLX": "1", "SYNAPSE_MODEL_PROFILE": "local"}, True),
    ({"STACK_TTS_MLX": "1", "SYNAPSE_MODEL_PROFILE": "local", "STACK_MTLS": "1"}, True),
    ({"STACK_TTS_MLX": "1"}, False),  # cloud profile: no relay exists
    ({"SYNAPSE_MODEL_PROFILE": "local"}, False),  # profile without the flag: 8713 stays closed
], ids=["flag+local", "flag+local+mtls", "flag-only", "local-only"])
def test_the_relay_overlay_is_layered_only_with_the_flag_and_the_local_profile(tmp_path, env, relay):
    _, args = compose_call(tmp_path, env)
    fs = files(args)
    r = "/r/deploy/compose.tts-mlx-relay.yaml"
    assert (r in fs) is relay, fs
    if relay:  # after the file whose EGRESS_FORWARD it replaces
        assert fs.index("/r/deploy/compose.local-models.yaml") < fs.index(r) < fs.index("/r/deploy/compose.tts-mlx.yaml")


def test_setup_installs_the_spacy_wheel_only_after_the_hash_check_and_the_sync():
    s = (REPO / "scripts" / "setup.sh").read_text()
    sync, check, install = s.index("uv sync --locked --project"), s.index("verify_manifest.py\" files --strict"), s.index("en_core_web_sm-3.8.0-py3-none-any.whl")
    assert sync < check < install
    assert "--no-deps --offline" in s and 'if [ -f "$wheel" ]' in s


def test_the_manifest_pins_the_mlx_model_and_the_spacy_wheel_failing_closed():
    m = tomllib.loads((REPO / "deploy" / "manifest.toml").read_text())
    by = {e["name"]: e for e in m["file"]}
    want = {"kokoro-82m-bf16-weights", "kokoro-82m-bf16-config", "kokoro-82m-bf16-voice-af_heart", "kokoro-82m-bf16-voice-am_liam",
            "en_core_web_sm-3.8.0-wheel"}
    assert want <= set(by)
    for n in want:
        e = by[n]
        assert e["optional"] is True  # absent on a machine that does not run the flag: no failure
        assert e["approved"] is True and len(e["sha256"]) == 64
        if "PLACEHOLDER" in e.get("note", ""):  # a hash not yet known: it can never match a real file, so a fetch fails closed
            assert set(e["sha256"]) == {"0"}


def test_the_default_path_is_untouched_by_the_flags_files():
    from tests.test_mtls_hops import merged
    text = yaml.safe_load((REPO / "deploy" / "compose.yaml").read_text())
    assert text["services"]["tts"]["image"] == "localhost/synapse-tts:latest"  # the container stays: it is the rollback
    assert text["x-worker-env"]["TTS_URL"] == "http://tts:8712/v1"
    agent_env = text["services"]["agent"]["environment"]
    assert agent_env["TTS_MODEL_REV"] == "${TTS_MODEL_REV:-1}"
    assert not {"TTS_MODEL", "TTS_HEALTH_PATH", "TTS_SERVER_NAME"} & set(agent_env)
    assert merged()["agent"]["environment"]["TTS_URL"] == "https://tts:8712/v1"  # mtls without the flag


def test_the_overlay_wins_over_the_mtls_file_and_changes_only_the_agents_speech_settings():
    from tests.test_mtls_hops import merge, merged
    mtls = merged()
    out = merge(mtls, yaml.safe_load(OVERLAY.read_text())["services"])
    assert out["agent"]["environment"]["TTS_URL"].startswith("${TTS_MLX_URL")
    assert {n for n in out if out[n] != mtls[n]} == {"agent"}
    before, after = mtls["agent"]["environment"], out["agent"]["environment"]
    assert {k for k in after if after[k] != before.get(k)} == {"TTS_URL", "TTS_SERVER_NAME", "TTS_MODEL", "TTS_MODEL_REV", "TTS_HEALTH_PATH"}


def gate_run(tmp_path, fn, env, manifest=None):
    """Runs one of stack.sh's gate functions with ROOT pointing at a scratch tree whose scripts/verify_manifest.py is the real one."""
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (root / ".venv" / "bin" / "python").unlink(missing_ok=True)
    (root / ".venv" / "bin" / "python").symlink_to(__import__("sys").executable)
    (root / "scripts" / "verify_manifest.py").write_text((REPO / "scripts" / "verify_manifest.py").read_text())
    start = TEXT.index(f"{fn}() {{")
    body = TEXT[start:TEXT.index("\n}\n", start) + 3]
    e = {k: v for k, v in os.environ.items() if not k.startswith(("STACK_", "MANIFEST"))} | env
    if manifest:
        e["MANIFEST"] = str(manifest)
    return subprocess.run(["sh", "-c", f'ROOT="{root}"\n{body}\n{fn}\necho passed'], capture_output=True, text=True, timeout=30, env=e)


def test_the_flag_is_refused_while_the_manifest_has_placeholders(tmp_path):
    m = tmp_path / "m.toml"
    m.write_text('[[file]]\nname="kokoro-x"\npath="snapshots/REVISION_PLACEHOLDER/w"\nsha256="%s"\noptional=true\napproved=true\n' % ("0" * 64))
    r = gate_run(tmp_path, "tts_mlx_manifest_gate", {"STACK_TTS_MLX": "1"}, m)
    assert r.returncode == 1 and "placeholder: kokoro-x" in r.stderr and "nothing started" in r.stderr and "passed" not in r.stdout
    assert gate_run(tmp_path, "tts_mlx_manifest_gate", {}, m).stdout.strip() == "passed"  # flag off: the placeholders do not matter
    m.write_text('[[file]]\nname="kokoro-x"\npath="w"\nsha256="%s"\noptional=true\napproved=true\n' % ("ab" * 32))
    assert gate_run(tmp_path, "tts_mlx_manifest_gate", {"STACK_TTS_MLX": "1"}, m).stdout.strip() == "passed"


def test_up_and_recreate_run_the_manifest_gate_before_anything_starts():
    up = TEXT[TEXT.index("\nup() {"):]
    assert up.index("tts_mlx_manifest_gate") < up.index("init_check") < up.index("podman machine start")
    rec = TEXT[TEXT.index("\nrecreate() {"):]
    assert rec.index("tts_mlx_manifest_gate") < rec.index("layered=")


def venv_stub(tmp_path, exit_code):
    stub = tmp_path / "root" / ".venv-stt" / "bin" / "python"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(f'#!/bin/sh\necho "$*" > "{tmp_path}/args"\nexit {exit_code}\n')
    stub.chmod(0o755)


def test_the_flag_is_refused_when_the_spacy_model_is_not_installed_in_the_mlx_venv(tmp_path):
    gate_run(tmp_path, "tts_mlx_spacy_gate", {})  # creates the scratch root
    venv_stub(tmp_path, 1)
    r = gate_run(tmp_path, "tts_mlx_spacy_gate", {"STACK_TTS_MLX": "1"})
    assert r.returncode == 1 and "en_core_web_sm" in r.stderr and "setup.sh" in r.stderr and "nothing started" in r.stderr
    assert "is_package('en_core_web_sm')" in (tmp_path / "args").read_text()  # the check asks the mlx venv, not the main one
    assert gate_run(tmp_path, "tts_mlx_spacy_gate", {}).stdout.strip() == "passed"  # flag off: no check
    venv_stub(tmp_path, 0)
    assert gate_run(tmp_path, "tts_mlx_spacy_gate", {"STACK_TTS_MLX": "1"}).stdout.strip() == "passed"


def test_up_and_recreate_run_the_spacy_gate_before_anything_starts():
    up = TEXT[TEXT.index("\nup() {"):]
    assert up.index("tts_mlx_spacy_gate") < up.index("init_check") < up.index("podman machine start")
    rec = TEXT[TEXT.index("\nrecreate() {"):]
    assert rec.index("tts_mlx_spacy_gate") < rec.index("layered=")


def test_the_flag_is_read_from_dot_env_and_the_shell_wins(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "stack.sh").write_text(TEXT)
    env = {k: v for k, v in os.environ.items() if k != "STACK_TTS_MLX"}

    def run(dot_env, extra):
        (tmp_path / ".env").write_text(dot_env)
        return subprocess.run(["sh", str(tmp_path / "scripts" / "stack.sh"), "status"], capture_output=True, text=True, timeout=30, env={**env, **extra})

    assert "got 'maybe'" in run("STACK_TTS_MLX=maybe\n", {}).stderr  # the .env line reached the strict check
    assert "got 'bad'" in run("STACK_TTS_MLX=1\n", {"STACK_TTS_MLX": "bad"}).stderr  # shell over .env


def report_rc(tmp_path, flag, tts_line, mlx_up):
    """Runs stack.sh's report() with stubbed probes; tts is the only service."""
    start = TEXT.index("\nreport() {") + 1
    body = TEXT[start:TEXT.index("\n}\n", start) + 3]
    stubs = (f'SERVICES=tts\nservice_line() {{ echo "{tts_line}"; }}\nstt_pid() {{ echo 1; }}\nstt_healthy() {{ :; }}\n'
             f'tts_mlx_pid() {{ echo 2; }}\ntts_mlx_healthy() {{ {"true" if mlx_up else "false"}; }}\n')
    e = {k: v for k, v in os.environ.items() if not k.startswith("STACK_")} | {"STACK_TTS_MLX": flag}
    r = subprocess.run(["sh", "-c", f"{stubs}{body}\nreport; echo rc=$?"], capture_output=True, text=True, timeout=30, env=e)
    return r.stdout


@pytest.mark.parametrize("flag,tts,mlx_up,rc", [
    ("1", "exited none -", True, 0),    # idle fallback stopped on purpose
    ("1", "exited none -", False, 1),   # the host speech service is down: still a failure
    ("0", "exited none -", True, 1),    # flag off: an exited tts is a failure
    ("1", "absent - -", True, 1),       # only an exited tts is excused
])
def test_status_excuses_the_idle_tts_container_only_while_the_host_speech_service_is_healthy(tmp_path, flag, tts, mlx_up, rc):
    out = report_rc(tmp_path, flag, tts, mlx_up)
    assert f"rc={rc}" in out
    assert "tts         " + tts in out  # the row is still printed
