"""stack.sh seed: waits for the services, verifies knowledge, runs the roster command silently, enforces 0600 and an ignored secrets/."""
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "stack.sh"
PASSWORD = "Hunter2-fake-password"


def stub(d, name, body):
    (d / name).write_text("#!/bin/sh\n" + body + "\n")
    (d / name).chmod(0o755)


def setup(tmp_path, ignore=True, model=True, ready=True, bank_code=200, exec_exit=0, cp_fail=False, cp_nofile=False, no_response=False, chmod_fail=False, no_roster=False, demo_seed="1", seed_err="", counts='{"customers":2,"cards":3}'):
    root = tmp_path / "root"
    (root / "results" / "stack" / "knowledge" / "docs").mkdir(parents=True)
    (root / "results" / "stack" / "knowledge" / "docs" / "a.md").write_text("x")
    (root / "results" / "stack" / "knowledge" / "docs" / "b.md").write_text("y")
    if model:
        (root / "models" / "bge-small-en-v1.5").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    if ignore:
        (root / ".gitignore").write_text(".secrets/\n")
    b = tmp_path / "bin"
    b.mkdir()
    stub(b, "curl", f"echo \"$*\" >> \"{tmp_path}/curl.log\"; cat > \"{tmp_path}/curl_stdin\"; " + f"case \"$*\" in *bank/counts*) " + ("exit 7; " if no_response else "") + f"echo '{counts}';; esac; case \"$*\" in *http_code*) printf '\\n{bank_code}\\n';; esac; " + ("exit 0" if ready else "exit 22"))
    log, ctr = tmp_path / "podman.log", tmp_path / "container_roster"
    stub(b, "podman", f"""echo "$*" >> "{log}"
case "$1" in
  inspect) echo "running healthy";; port) echo x;;
  exec) case "$2" in
    synapse-console-1) case "$3" in
      printenv) {"exit 1" if demo_seed is None else f"printf '%s\\n' '{demo_seed}'"};;
      test) [ -f "{ctr}" ];;
      sh) echo "{PASSWORD}"; echo '{seed_err}' >&2; [ {exec_exit} -eq 0 ] || exit {exec_exit}; [ {'1' if no_roster else '0'} -eq 1 ] || echo "{PASSWORD}" > "{ctr}";;
      *) rm -f "{ctr}";; esac;;
    *) echo '{{"status": "ok", "passages": 7}}';; esac;;
  cp) {"exit 1" if cp_fail else ":"}; {"exit 0" if cp_nofile else ":"}; cat "{ctr}" > "$3"; chmod 644 "$3";;
esac""")
    if chmod_fail:
        stub(b, "chmod", 'case "$1" in 600) exit 1;; esac; exec /bin/chmod "$@"')
    (root / "results" / "stack").mkdir(parents=True, exist_ok=True)
    (root / "results" / "stack" / "staff_token").write_text("STAFFTOKEN-" + "x" * 40 + "\n")
    return root, f"{b}:{os.environ['PATH']}"


def run(root, path, wait="2", flags="", stack_demo="1", args="", mtls=None):
    text = STACK.read_text()
    fns = text[text.index("service_line() {"):text.index("# prints one line per service")] + text[text.index("# seed: verify"):text.index("usage() {")]
    env = {**os.environ, "PATH": path, "SEED_WAIT_SECS": wait}
    env.pop("STACK_DEMO", None)
    if stack_demo is not None:
        env["STACK_DEMO"] = stack_demo
    env.pop("STACK_MTLS", None)
    if mtls is not None:
        env["STACK_MTLS"] = mtls
    return subprocess.run(["sh", *([flags] if flags else []), "-c", f'ROOT="{root}"\nP=synapse\nOUT="{root}/results/stack"\nlive_pki="{root}/pki"\n{fns}\nseed {args}\n'], capture_output=True, text=True, timeout=30, env=env)


def test_happy_path_lines_and_second_run_identical(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert "bank: already present 2 customers, 3 cards" in lines and "knowledge: already present 2" in lines and "knowledge: passages 7" in lines and lines[-1] == "seed ok"
    assert PASSWORD not in r.stdout + r.stderr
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
    assert r.returncode == 1 and "seed FAILED: .secrets/ not gitignored" in r.stdout


def test_repo_ignores_secrets():
    assert subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", ".secrets/demo/demo-roster.md"]).returncode == 0


def test_token_never_appears_under_sh_x(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, flags="-x")
    assert r.returncode == 0 and "STAFFTOKEN" not in r.stdout + r.stderr


def test_bank_auth_and_empty_messages_differ(tmp_path):
    root, path = setup(tmp_path, bank_code=403, counts="{}")
    assert run(root, path).stdout.strip().endswith("seed FAILED: bank auth (HTTP 403)")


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


def podman_log(tmp_path):
    return (tmp_path / "podman.log").read_text().splitlines()


CLEANUP = "exec synapse-console-1 rm -f /tmp/demo-roster.md"


def test_roster_is_copied_to_a_0600_file_in_a_0700_dir_and_the_container_copy_removed(tmp_path):
    root, path = setup(tmp_path)
    old = os.umask(0o022)
    try:
        r = run(root, path)
    finally:
        os.umask(old)
    assert r.returncode == 0 and (root / ".secrets" / "demo" / "demo-roster.md").stat().st_mode & 0o777 == 0o600
    assert (root / ".secrets" / "demo").stat().st_mode & 0o777 == 0o700
    log = podman_log(tmp_path)
    assert "exec synapse-console-1 sh -c umask 077; exec python -m synapse.console seed --out \"$0\" /tmp/demo-roster.md" in log
    assert log[-1] == CLEANUP and not (tmp_path / "container_roster").exists()
    assert PASSWORD not in r.stdout + r.stderr + " ".join(log)


def test_failed_exec_exits_1_and_still_removes_the_container_copy(tmp_path):
    root, path = setup(tmp_path, exec_exit=2)
    r = run(root, path)
    assert r.returncode == 1 and "roster seed exited 2" in r.stdout and PASSWORD not in r.stdout + r.stderr
    assert podman_log(tmp_path)[-1] == CLEANUP and not (root / ".secrets" / "demo" / "demo-roster.md").exists()


def test_failed_cp_exits_1_removes_the_host_file_and_the_container_copy(tmp_path):
    root, path = setup(tmp_path, cp_fail=True)
    (root / ".secrets" / "demo").mkdir(parents=True)
    (root / ".secrets" / "demo" / "demo-roster.md").write_text("half")
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: roster copy failed" in r.stdout
    assert podman_log(tmp_path)[-1] == CLEANUP and not (root / ".secrets" / "demo" / "demo-roster.md").exists()


def test_cp_that_leaves_no_file_says_so_and_cleans_up(tmp_path):
    root, path = setup(tmp_path, cp_nofile=True)
    r = run(root, path)
    assert r.returncode == 1 and "seed FAILED: roster file not created" in r.stdout and podman_log(tmp_path)[-1] == CLEANUP


def test_sh_x_shows_no_secret(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, flags="-x")
    assert r.returncode == 0 and PASSWORD not in r.stdout + r.stderr


def test_chmod_failure_removes_the_host_file_and_exits_1(tmp_path):
    root, path = setup(tmp_path, chmod_fail=True)
    r = run(root, path)
    assert r.returncode == 1 and "roster file chmod failed" in r.stdout and not (root / ".secrets" / "demo" / "demo-roster.md").exists()


def test_existing_secrets_dir_is_made_0700(tmp_path):
    root, path = setup(tmp_path)
    (root / ".secrets" / "demo").mkdir(parents=True, mode=0o755)
    (root / ".secrets" / "demo").chmod(0o755)
    assert run(root, path).returncode == 0 and (root / ".secrets" / "demo").stat().st_mode & 0o777 == 0o700


def test_roster_command_runs_under_umask_077(tmp_path):
    root, path = setup(tmp_path)
    run(root, path)
    assert "umask 077; exec python -m synapse.console seed --out" in (tmp_path / "podman.log").read_text()


def test_stack_demo_layers_compose_demo_yaml_on_every_compose_call_and_is_off_by_default(tmp_path):
    b = tmp_path / "bin"
    b.mkdir()
    stub(b, "podman", 'printf "%s\\n" "$*"')
    text = STACK.read_text()
    fn = text[text.index("compose() {"):text.index("project_containers() {")]

    def args(demo):
        env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}"}
        env.pop("STACK_DEMO", None)
        if demo is not None:
            env["STACK_DEMO"] = demo
        r = subprocess.run(["sh", "-c", f'set -eu\nROOT=/r\nENV_FILE=/r/.env\n{fn}\ncompose up -d --wait\n'], capture_output=True, text=True, timeout=10, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    base = "compose --env-file /r/.env -f /r/deploy/compose.yaml"
    assert args(None) == args("0") == f"{base} up -d --wait"
    assert args("1") == f"{base} -f /r/deploy/compose.demo.yaml up -d --wait"


def test_refuses_when_console_lacks_the_demo_seed_flag(tmp_path):
    for flag in (None, "0", "true", " 1"):
        root, path = setup(tmp_path / f"f{flag}".replace(" ", "_"), demo_seed=flag)
        r = run(root, path)
        assert r.returncode == 1 and "seed FAILED: console lacks SYNAPSE_DEMO_SEED=1 (start the stack with deploy/compose.demo.yaml)" in r.stdout, (flag, r.stdout)
        log = (tmp_path / f"f{flag}".replace(" ", "_") / "podman.log").read_text()
        assert "sh -c" not in log and "cp " not in log and "printenv SYNAPSE_DEMO_SEED" in log


def test_flag_value_is_never_echoed(tmp_path):
    root, path = setup(tmp_path, demo_seed="SECRETVALUE")
    r = run(root, path)
    assert r.returncode == 1 and "SECRETVALUE" not in r.stdout + r.stderr


NO_STACK_DEMO = "seed FAILED: STACK_DEMO=1 is not set (the demo stack is started with STACK_DEMO=1)"


def test_refuses_unless_stack_demo_is_exactly_1_before_any_podman_call(tmp_path):
    for v in (None, "0", "true", " 1"):
        d = tmp_path / f"d{v}".replace(" ", "_")
        root, path = setup(d)
        r = run(root, path, stack_demo=v)
        assert r.returncode == 1 and r.stdout.strip() == NO_STACK_DEMO, (v, r.stdout)
        assert not (d / "podman.log").exists(), v


def test_happy_path_roster_exec_has_no_forced_env(tmp_path):
    root, path = setup(tmp_path)
    assert run(root, path).returncode == 0
    execs = [x for x in podman_log(tmp_path) if "synapse.console seed" in x]
    assert execs == ['exec synapse-console-1 sh -c umask 077; exec python -m synapse.console seed --out "$0" /tmp/demo-roster.md']

def test_stack_demo_banner_only_when_exactly_1(tmp_path):
    text = STACK.read_text()
    fn = text[text.index("demo_banner() {"):text.index("project_containers() {")]

    def err(demo):
        env = {k: v for k, v in os.environ.items() if k != "STACK_DEMO"}
        if demo is not None:
            env["STACK_DEMO"] = demo
        r = subprocess.run(["sh", "-c", f"set -eu\n{fn}\ndemo_banner\n"], capture_output=True, text=True, timeout=10, env=env)
        assert r.returncode == 0 and r.stdout == ""
        return r.stderr

    assert err("1").startswith("DEMO MODE: STACK_DEMO=1, demo accounts and /demo/simulator are ON")
    assert err(None) == err("0") == err("true") == ""
    assert "  demo_banner\n" in text and "status() { demo_banner;" in text


def test_second_run_where_seed_writes_no_roster_keeps_the_host_roster_untouched(tmp_path):
    root, path = setup(tmp_path)
    assert run(root, path).returncode == 0
    host = root / ".secrets" / "demo" / "demo-roster.md"
    first = host.read_text()
    root2, path2 = setup(tmp_path / "again", no_roster=True)
    (root2 / ".secrets" / "demo").mkdir(parents=True, mode=0o700)
    (root2 / ".secrets" / "demo" / "demo-roster.md").write_text(first)
    (root2 / ".secrets" / "demo" / "demo-roster.md").chmod(0o600)
    r = run(root2, path2)
    assert r.returncode == 0 and r.stdout.splitlines()[-1] == "seed ok" and "roster: unchanged" in r.stdout
    assert (root2 / ".secrets" / "demo" / "demo-roster.md").read_text() == first and (root2 / ".secrets" / "demo" / "demo-roster.md").stat().st_mode & 0o777 == 0o600
    assert PASSWORD not in r.stdout + r.stderr


def test_no_container_roster_and_no_host_roster_fails_naming_rotate(tmp_path):
    root, path = setup(tmp_path, no_roster=True)
    r = run(root, path)
    assert r.returncode == 1 and "run seed --rotate" in r.stdout


def test_flag_unset_refuses_even_when_users_exist_and_a_roster_is_on_disk(tmp_path):
    root, path = setup(tmp_path, demo_seed=None, no_roster=True)
    (root / ".secrets" / "demo").mkdir(parents=True, mode=0o700)
    (root / ".secrets" / "demo" / "demo-roster.md").write_text("old")
    r = run(root, path)
    assert r.returncode == 1 and "console lacks SYNAPSE_DEMO_SEED=1" in r.stdout and "roster: unchanged" not in r.stdout and "seed ok" not in r.stdout
    assert not any("synapse.console seed" in x for x in podman_log(tmp_path))


def test_flag_set_rerun_with_users_enabled_is_unchanged_rc0_and_forgotten_users_rc3(tmp_path):
    root, path = setup(tmp_path / "a", demo_seed="1", no_roster=True)
    (root / ".secrets" / "demo").mkdir(parents=True, mode=0o700)
    (root / ".secrets" / "demo" / "demo-roster.md").write_text("old")
    r = run(root, path)
    assert r.returncode == 0 and "roster: unchanged" in r.stdout and r.stdout.splitlines()[-1] == "seed ok"
    root, path = setup(tmp_path / "b", demo_seed="1", exec_exit=3)
    r = run(root, path)
    assert r.returncode == 1 and "roster seed exited 3" in r.stdout and "unchanged" not in r.stdout


HINT = "credentials file missing: run seed --rotate"


def test_rc3_hint_reaches_the_operator_on_stderr_not_stdout_and_no_secret_does(tmp_path):
    root, path = setup(tmp_path, exec_exit=3, seed_err=HINT)
    r = run(root, path)
    assert r.returncode == 1 and "roster seed exited 3" in r.stdout
    assert HINT in r.stderr and HINT not in r.stdout
    assert PASSWORD not in r.stdout + r.stderr


def test_seed_stderr_is_silent_on_success(tmp_path):
    root, path = setup(tmp_path, seed_err="noise")
    r = run(root, path)
    assert r.returncode == 0 and r.stderr == ""


def test_rotate_passes_through_and_the_roster_is_copied(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, args="--rotate")
    assert r.returncode == 0 and r.stdout.splitlines()[-1] == "seed ok" and "roster: ok" in r.stdout
    assert (root / ".secrets" / "demo" / "demo-roster.md").read_text().strip() == PASSWORD
    assert "exec synapse-console-1 sh -c umask 077; exec python -m synapse.console seed --rotate --out \"$0\" /tmp/demo-roster.md" in podman_log(tmp_path)


def test_without_rotate_the_seed_command_has_no_rotate(tmp_path):
    root, path = setup(tmp_path)
    assert run(root, path).returncode == 0
    assert "exec synapse-console-1 sh -c umask 077; exec python -m synapse.console seed --out \"$0\" /tmp/demo-roster.md" in podman_log(tmp_path)
    assert not any("--rotate" in x for x in podman_log(tmp_path))


def test_dispatcher_accepts_only_seed_and_seed_rotate_and_usage_names_it(tmp_path):
    text = STACK.read_text()
    assert 'seed) case "$*" in "" | --rotate) seed "$@" ;; *) usage ;; esac ;;' in text and "| seed [--rotate]" in text
    r = subprocess.run(["sh", str(STACK), "seed", "--bogus"], capture_output=True, text=True, env={**os.environ, "PATH": "/usr/bin:/bin"})
    assert r.returncode == 64 and "seed [--rotate]" in r.stderr


def test_callstate_probes_use_plain_http_without_mtls(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, mtls="0")
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp_path / "curl.log").read_text()  # -w's newline splits a call over two lines, so the whole log is checked
    assert log.count("http://127.0.0.1:8800/\n") == 1 and log.count("http://127.0.0.1:8800/staff/bank/counts\n") == 1
    assert "https://127.0.0.1:8800" not in log and "--cacert" not in log


def test_callstate_probes_use_https_and_the_local_ca_under_mtls(tmp_path):
    root, path = setup(tmp_path)
    r = run(root, path, mtls="1")
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp_path / "curl.log").read_text()
    assert log.count("https://127.0.0.1:8800/\n") == 1 and log.count("https://127.0.0.1:8800/staff/bank/counts\n") == 1
    assert "http://127.0.0.1:8800" not in log
    # 8800 asks for no client certificate (compose.mtls.yaml), so both calls pass the CA only
    assert log.count(f"--cacert {root}/pki/ops-client/ca.crt ") == 2 and "--cert " not in log and "--key " not in log


def test_callstate_down_under_mtls_exits_2(tmp_path):
    root, path = setup(tmp_path, ready=False)
    r = run(root, path, wait="1", mtls="1")
    assert r.returncode == 2 and r.stdout.strip() == "seed FAILED: callstate not ready"
    assert "https://127.0.0.1:8800/" in (tmp_path / "curl.log").read_text()
