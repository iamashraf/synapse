"""stack.sh and the otel profile: telemetry is opt-in (only STACK_OTEL=1 layers the overlay and profile), and a caller's
COMPOSE_PROFILES never reaches compose. Fake podman, nothing runs."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "scripts" / "stack.sh").read_text()
FNS = TEXT[TEXT.index("compose() {"):TEXT.index("demo_banner()")]


def run(tmp_path, call, env=None):
    tmp_path.mkdir(exist_ok=True)
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "scripts" / "verify_manifest.py", root / "scripts")
    (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    py = root / ".venv" / "bin" / "python"
    py.unlink(missing_ok=True)
    py.symlink_to(sys.executable)
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "podman.log"
    (b / "podman").write_text(f'#!/bin/sh\necho "profiles=[${{COMPOSE_PROFILES-UNSET}}] $*" >> "{log}"\n')
    (b / "podman").chmod(0o755)
    e = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", **(env or {})}
    (root / ".env").write_text("COMPOSE_PROFILES=otel\n")
    script = f'ROOT="{root}"\nOUT="$ROOT/results/stack"\nENV_FILE="$ROOT/.env"\n{FNS}\n{call}\n'
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=e)
    return r, log.read_text() if log.exists() else ""


def test_a_callers_or_the_env_files_compose_profiles_never_reaches_compose(tmp_path):
    """Set and empty in compose's process env: both docker-compose and podman-compose then ignore the .env file's line."""
    r, log = run(tmp_path, "compose up -d", env={"COMPOSE_PROFILES": "otel,studio-assistant"})
    assert r.returncode == 0 and log.startswith("profiles=[] ")
    r, log = run(tmp_path / "b", "compose up -d --no-deps --force-recreate agent")
    assert r.returncode == 0 and log.startswith("profiles=[] ") and "otel" not in log.split(" ", 1)[1]


def test_compose_is_the_only_way_the_script_runs_compose():
    assert TEXT.count("podman compose") == 1 and "docker-compose" not in TEXT


def test_stack_otel_layers_the_overlay_and_the_profile_only_under_the_flag(tmp_path):
    r, log = run(tmp_path / "a", "compose up -d", env={"STACK_OTEL": "1"})
    assert r.returncode == 0 and "/deploy/compose.otel.yaml --profile otel up -d" in log
    r, log = run(tmp_path / "b", "compose up -d")
    assert r.returncode == 0 and "compose.otel.yaml" not in log and "--profile otel" not in log


@pytest.mark.parametrize("script, start", [("setup.sh", "for ref in $("), ("stack.sh", "  refs=\"$(")])
def test_the_image_loops_pull_the_otel_images_like_any_other(tmp_path, script, start):
    """setup.sh pulls, and stack.sh up requires, otel-collector, prometheus and grafana as it does every digest-pinned image."""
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
    assert "opentelemetry-collector" in seen and "prom/prometheus" in seen and "grafana/grafana" in seen
