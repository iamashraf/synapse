"""stack.sh seed: waits for the services, verifies knowledge, runs the roster command silently, enforces 0600 and an ignored secrets/."""
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "stack.sh"
PASSWORD = "Hunter2-fake-password"


def stub(d, name, body):
    (d / name).write_text("#!/bin/sh\n" + body + "\n")
    (d / name).chmod(0o755)


def setup(tmp_path, ignore=True, model=True, mode="600", ready=True, bank_code=200, create=True, py_exit=0, no_response=False, counts='{"customers":2,"cards":3}'):
    root = tmp_path / "root"
    (root / "knowledge" / "docs").mkdir(parents=True)
    (root / "knowledge" / "docs" / "a.md").write_text("x")
    (root / "knowledge" / "docs" / "b.md").write_text("y")
    if model:
        (root / "models" / "bge-small-en-v1.5").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    if ignore:
        (root / ".gitignore").write_text("secrets/\n")
    b = tmp_path / "bin"
    b.mkdir()
    stub(b, "curl", f"cat > \"{tmp_path}/curl_stdin\"; " + f"case \"$*\" in *bank/counts*) " + ("exit 7; " if no_response else "") + f"echo '{counts}';; esac; case \"$*\" in *http_code*) printf '\\n{bank_code}\\n';; esac; " + ("exit 0" if ready else "exit 22"))
    stub(b, "podman", 'case "$1" in inspect) echo "running healthy";; port) echo "x";; exec) echo \'{"status": "ok", "passages": 7}\';; esac')
    stub(b, "python", f'echo "{PASSWORD}"; echo "{PASSWORD}" >&2; ' + (f'touch "$5"; [ {mode} = 600 ] || chmod {mode} "$5"' if create else "true") + f"; exit {py_exit}")  # python -m synapse.console seed --out FILE
    (root / "results" / "stack").mkdir(parents=True)
    (root / "results" / "stack" / "staff_token").write_text("STAFFTOKEN-" + "x" * 40 + "\n")
    return root, f"{b}:{os.environ['PATH']}"


def run(root, path, wait="2", flags=""):
    text = STACK.read_text()
    fns = text[text.index("service_line() {"):text.index("# prints one line per service")] + text[text.index("# seed: verify"):text.index("usage() {")]
    return subprocess.run(["sh", *([flags] if flags else []), "-c", f'ROOT="{root}"\nOUT="{root}/results/stack"\n{fns}\nseed\n'], capture_output=True, text=True, timeout=30, env={**os.environ, "PATH": path, "SEED_WAIT_SECS": wait})


def test_happy_path_lines_and_second_run_identical(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert "bank: already present 2 customers, 3 cards" in lines and "knowledge: already present 2" in lines and "knowledge: passages 7" in lines and lines[-1] == "seed ok"
    assert PASSWORD not in r.stdout + r.stderr  # the roster command's output never reaches ours
    assert run(root, path).stdout == r.stdout


def test_never_ready_service_exits_2(tmp_path):
    root, path = setup(tmp_path, ready=False)
    r = run(root, path, wait="1")
    assert r.returncode == 2 and r.stdout.strip() == "seed FAILED: callstate not ready"


def test_empty_bank_exits_1(tmp_path):
    root, path = setup(tmp_path, counts='{"customers":0,"cards":0}')
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: bank empty" in r.stdout and "STAFFTOKEN" not in r.stdout + r.stderr


def test_missing_model_exits_1(tmp_path):
    root, path = setup(tmp_path, model=False)
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: knowledge model missing, run scripts/fetch_models.py" in r.stdout


def test_unignored_secrets_exits_1(tmp_path):
    root, path = setup(tmp_path, ignore=False)
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: secrets/ not gitignored" in r.stdout


def test_roster_file_not_0600_exits_1(tmp_path):
    root, path = setup(tmp_path, mode="644")
    r = run(root, path)
    assert r.returncode == 1 and "not 600" in r.stdout and PASSWORD not in r.stdout + r.stderr


def test_repo_ignores_secrets():
    assert subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", "secrets/demo-roster.md"]).returncode == 0


def test_token_never_appears_under_sh_x(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, flags="-x")
    assert r.returncode == 0 and "STAFFTOKEN" not in r.stdout + r.stderr


def test_roster_file_is_created_0600_under_umask_077(tmp_path):
    root, path = setup(tmp_path)  # the stub never chmods: the mode is the umask's
    old = os.umask(0o022)
    try:
        r = run(root, path)
    finally:
        os.umask(old)
    assert r.returncode == 0 and (root / "secrets" / "demo-roster.md").stat().st_mode & 0o777 == 0o600
    assert (root / "secrets").stat().st_mode & 0o777 == 0o700


def test_bad_mode_removes_the_roster_file(tmp_path):
    root, path = setup(tmp_path, mode="644")
    assert run(root, path).returncode == 1 and not (root / "secrets" / "demo-roster.md").exists()


def test_bank_auth_and_empty_messages_differ(tmp_path):
    root, path = setup(tmp_path, bank_code=403, counts="{}")
    assert run(root, path).stdout.strip().endswith("seed FAILED: bank auth (HTTP 403)")


def test_roster_exit_0_without_a_file_says_so(tmp_path):
    root, path = setup(tmp_path, create=False)
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: roster file not created" in r.stdout


def test_curl_stdin_is_exactly_the_header_and_token(tmp_path):
    root, path = setup(tmp_path)
    run(root, path)
    assert (tmp_path / "curl_stdin").read_text() == "X-Staff-Token: STAFFTOKEN-" + "x" * 40 + "\n"


def test_bank_503_other_codes_and_no_response_are_told_apart(tmp_path):
    for kw, want in (({"bank_code": 503}, "bank auth (HTTP 503)"), ({"bank_code": 500}, "bank check failed (HTTP 500)"),
                     ({"no_response": True}, "bank check failed (no response)")):
        root, path = setup(tmp_path / str(len(want)), **kw)
        r = run(root, path)
        assert r.returncode == 1 and r.stdout.strip().endswith("seed FAILED: " + want), (kw, r.stdout)


def test_roster_command_exit_2_is_reported_as_exit_1(tmp_path):
    root, path = setup(tmp_path, py_exit=2)
    r = run(root, path)
    assert r.returncode == 1 and "roster seed exited 2" in r.stdout
