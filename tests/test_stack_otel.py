"""stack.sh and the owner's otel image gate: every compose call that could start otel-collector, prometheus or grafana runs
`verify_manifest.py approved --all` first, and a caller's COMPOSE_PROFILES never reaches compose. Fake podman, nothing runs."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "scripts" / "stack.sh").read_text()
FNS = TEXT[TEXT.index("otel_gate() {"):TEXT.index("demo_banner()")]
HELD = '[[image]]\nname="otel-collector"\nref="x@sha256:1"\napproved={a}\n[[image]]\nname="prometheus"\nref="y@sha256:2"\napproved={a}\n[[image]]\nname="grafana"\nref="g@sha256:3"\napproved={a}\n'


def run(tmp_path, call, approved=False, env=None):
    tmp_path.mkdir(exist_ok=True)
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "scripts" / "verify_manifest.py", root / "scripts")
    (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    py = root / ".venv" / "bin" / "python"
    py.unlink(missing_ok=True)
    py.symlink_to(sys.executable)
    manifest = tmp_path / "m.toml"
    manifest.write_text(HELD.format(a="true" if approved else "false"))
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "podman.log"
    (b / "podman").write_text(f'#!/bin/sh\necho "profiles=[${{COMPOSE_PROFILES-UNSET}}] $*" >> "{log}"\n')
    (b / "podman").chmod(0o755)
    e = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "MANIFEST": str(manifest), **(env or {})}
    (root / ".env").write_text("COMPOSE_PROFILES=otel\n")
    script = f'ROOT="{root}"\nOUT="$ROOT/results/stack"\nENV_FILE="$ROOT/.env"\n{FNS}\n{call}\n'
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=e)
    return r, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("call", ["compose up -d otel-collector", "compose up -d --no-deps prometheus", "compose up -d --no-deps grafana",
                                  "compose --profile otel up -d", "compose up -d --force-recreate otel-collector agent"])
def test_unapproved_otel_service_never_reaches_compose(tmp_path, call):
    r, log = run(tmp_path, call)
    assert r.returncode == 1 and "otel: telemetry needs otel-collector, prometheus and grafana approved" in r.stderr and log == ""


def test_a_callers_or_the_env_files_compose_profiles_never_reaches_compose(tmp_path):
    """Set and empty in compose's process env: both docker-compose and podman-compose then ignore the .env file's line."""
    r, log = run(tmp_path, "compose up -d", env={"COMPOSE_PROFILES": "otel,studio-assistant"})
    assert r.returncode == 0 and log.startswith("profiles=[] ")
    r, log = run(tmp_path / "b", "compose up -d --no-deps --force-recreate agent")
    assert r.returncode == 0 and log.startswith("profiles=[] ") and "otel" not in log.split(" ", 1)[1]


def test_other_services_are_not_blocked_by_the_held_images(tmp_path):
    r, log = run(tmp_path, "compose up -d --no-deps agent callstate")
    assert r.returncode == 0 and "up -d --no-deps agent callstate" in log


def test_once_approved_the_otel_services_start(tmp_path):
    r, log = run(tmp_path, "compose --profile otel up -d --no-deps grafana prometheus otel-collector", approved=True)
    assert r.returncode == 0 and "--profile otel up -d --no-deps grafana prometheus otel-collector" in log


def test_compose_is_the_only_way_the_script_runs_compose():
    assert TEXT.count("podman compose") == 1 and "docker-compose" not in TEXT


def test_stack_otel_layers_the_overlay_and_the_profile_only_after_the_gate(tmp_path):
    r, log = run(tmp_path / "a", "compose up -d", env={"STACK_OTEL": "1"})
    assert r.returncode == 1 and log == ""
    r, log = run(tmp_path / "b", "compose up -d", approved=True, env={"STACK_OTEL": "1"})
    assert r.returncode == 0 and "/deploy/compose.otel.yaml --profile otel up -d" in log
    r, log = run(tmp_path / "c", "compose up -d", approved=True)
    assert r.returncode == 0 and "compose.otel.yaml" not in log and "--profile otel" not in log


@pytest.mark.parametrize("script, start", [("setup.sh", "for ref in $("), ("stack.sh", "  refs=\"$(")])
def test_the_image_loops_skip_an_unapproved_held_image(tmp_path, script, start):
    """setup.sh never pulls, and stack.sh up never needs, otel-collector, prometheus or grafana before the owner approves them."""
    text = (REPO / "scripts" / script).read_text()
    i = text.index(start)
    loop = text[i:text.index("done", i) + 4]
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "deploy").mkdir()
    shutil.copy(REPO / "scripts" / "verify_manifest.py", root / "scripts")
    shutil.copy(REPO / "deploy" / "compose.yaml", root / "deploy")
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").symlink_to(sys.executable)
    b = tmp_path / "bin"
    b.mkdir()
    log = tmp_path / "podman.log"
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 0\n')
    (b / "podman").chmod(0o755)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "MANIFEST": str(REPO / "deploy" / "manifest.toml")}
    r = subprocess.run(["sh", "-c", f'ROOT="{root}"\n{loop}\n'], capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stderr
    seen = log.read_text()
    assert "langfuse/langfuse@sha256" in seen
    assert "opentelemetry-collector" not in seen and "prom/prometheus" not in seen and "grafana/grafana" not in seen
