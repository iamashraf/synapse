"""stack.sh studio: token made 0600 and never printed, kept on rerun, additive up only (no down -v / volume rm)."""
import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TEXT = (REPO / "scripts" / "stack.sh").read_text()
FNS = TEXT[TEXT.index("compose() {"):TEXT.index("demo_banner()")] + TEXT[TEXT.index("ensure_studio_secrets() {"):TEXT.index("usage() {")]


def run(tmp_path, call="studio", mtls="0"):
    root = tmp_path / "root"
    (root / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    py = root / ".venv" / "bin" / "python"  # stands in for audit_verify keygen: makes the key folder
    py.write_text('#!/bin/sh\nmkdir -p "$4"\n')
    py.chmod(0o755)
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/podman.log"\n')
    (b / "podman").chmod(0o755)
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_MTLS": mtls}
    script = f'ROOT="{root}"\nOUT="$ROOT/results/stack"\nENV_FILE="$ROOT/.env"\nmtls_prepare() {{ echo mtls_prepare >> "{tmp_path}/podman.log"; }}\nplaceholders_for_missing() {{ :; }}\n{FNS}\n{call}\n'
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=env), root / ".secrets" / "studio" / "token"


def test_token_created_0600_never_printed_and_kept(tmp_path):
    r, tok = run(tmp_path)
    assert r.returncode == 0, r.stderr
    t = tok.read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{48}", t) and (tok.stat().st_mode & 0o777) == 0o600
    assert t not in r.stdout + r.stderr
    assert tok.parent.stat().st_mode & 0o777 == 0o700
    r2, _ = run(tmp_path)
    assert tok.read_text().strip() == t  # rerun never rotates
    assert t not in r2.stdout + r2.stderr


def test_gateway_token_made_0600_distinct_never_printed_and_kept(tmp_path):
    r, tok = run(tmp_path)
    gw = tok.parent / "gateway_token"
    g = gw.read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{48}", g) and (gw.stat().st_mode & 0o777) == 0o600
    assert g != tok.read_text().strip() and g not in r.stdout + r.stderr
    run(tmp_path)
    assert gw.read_text().strip() == g  # rerun never rotates


def test_studio_is_additive_up_only(tmp_path):
    r, _ = run(tmp_path)
    log = (tmp_path / "podman.log").read_text()
    assert "--profile studio-assistant up -d --no-deps studio studio-assistant" in log
    body = TEXT[TEXT.index("\nstudio() {"):TEXT.index("\n}", TEXT.index("\nstudio() {"))]  # the function only
    assert "down" not in body and "volume rm" not in body and " -v" not in body
    assert "mtls_prepare" not in log  # STACK_MTLS=0: plain path


def test_mtls_prepares_certificates_first(tmp_path):
    run(tmp_path, mtls="1")
    assert "mtls_prepare" in (tmp_path / "podman.log").read_text()


def test_dispatch_and_usage():
    assert re.search(r"^  studio\) ", TEXT, re.M) and "| studio" in TEXT


def test_knowledge_read_token_made_0600_never_printed_kept_and_not_in_the_studio_dir(tmp_path):
    r, tok = run(tmp_path, call="ensure_knowledge_read_token")
    assert r.returncode == 0, r.stderr
    f = tmp_path / "root" / ".secrets" / "knowledge" / "read_token"
    t = f.read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{48}", t) and (f.stat().st_mode & 0o777) == 0o600 and f.parent.stat().st_mode & 0o777 == 0o700
    assert t not in r.stdout + r.stderr and not tok.parent.exists()
    run(tmp_path, call="ensure_knowledge_read_token")
    assert f.read_text().strip() == t   # never rotated


def test_every_stack_path_that_runs_compose_makes_the_knowledge_token():
    for cmd in ("down)", "reset)", "logs)"):
        line = next(l for l in TEXT.splitlines() if l.strip().startswith(cmd))
        assert "ensure_knowledge_read_token" in line, cmd
    assert "ensure_knowledge_read_token" in TEXT[TEXT.index("\nup() {"):TEXT.index("\nstudio() {")]


def test_knowledge_write_token_made_0600_never_printed_kept_and_not_the_read_token(tmp_path):
    r, _ = run(tmp_path, call="ensure_knowledge_write_token")
    assert r.returncode == 0, r.stderr
    run(tmp_path, call="ensure_knowledge_read_token")
    d = tmp_path / "root" / ".secrets" / "knowledge"
    w, rd = (d / "write_token").read_text().strip(), (d / "read_token").read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{48}", w) and w != rd and ((d / "write_token").stat().st_mode & 0o777) == 0o600
    assert w not in r.stdout + r.stderr
    run(tmp_path, call="ensure_knowledge_write_token")
    assert (d / "write_token").read_text().strip() == w   # never rotated


def test_every_stack_path_that_runs_compose_makes_the_knowledge_write_token():
    for cmd in ("down)", "reset)", "logs)"):
        line = next(l for l in TEXT.splitlines() if l.strip().startswith(cmd))
        assert "ensure_knowledge_write_token" in line, cmd
    assert "ensure_knowledge_write_token" in TEXT[TEXT.index("\nup() {"):TEXT.index("\nstudio() {")]
