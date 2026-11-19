"""reset/down never delete the shared Langfuse volumes; only `reset --wipe-langfuse-instance` (terminal + typed phrase) does."""
import os
import pty
import re
import sys
import time
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
STACK = ROOT / "scripts" / "stack.sh"
TEXT = STACK.read_text()
LF = ["langfuse_postgres_data", "langfuse_clickhouse_data", "langfuse_clickhouse_logs", "langfuse_minio_data", "langfuse_redis_data"]


def compose_volumes():
    names = set()
    for f in ("compose.yaml", "compose.demo.yaml"):
        names |= set(yaml.safe_load((ROOT / "deploy" / f).read_text()).get("volumes") or {})
    return names


def test_volume_allow_lists_match_the_compose_files():
    syn = re.search(r'^SYNAPSE_VOLUMES="(.*)"$', TEXT, re.M).group(1).split()
    lf = re.search(r'^LANGFUSE_VOLUMES="(.*)"$', TEXT, re.M).group(1).split()
    assert sorted(lf) == sorted(LF)
    assert set(syn) | set(lf) == compose_volumes() and not set(syn) & set(lf)


def fn(name, end):
    return TEXT[TEXT.index(name + "() {"):TEXT.index(end)]


def harness(tmp_path, args, stdin=None, existing=(), exec_fails=False):
    """Run the real reset() and volume helpers with a recording fake podman; down/compose are stubs."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    log = tmp_path / "podman.log"
    (bin_ / "podman").write_text(
        '#!/bin/sh\necho "$*" >> "%s"\n'
        'if [ "$1 $2" = "volume exists" ]; then case " %s " in *" $3 "*) exit 0;; *) exit 1;; esac; fi\n'
        'if [ "$1" = exec ]; then [ %d = 1 ] && exit 1; echo "synapse / synapse"; echo "sibling project / sibling_agent"; fi\nexit 0\n' % (log, " ".join(existing), exec_fails))
    (bin_ / "podman").chmod(0o755)
    out = tmp_path / "results" / "stack"
    (out / "callstate").mkdir(parents=True, exist_ok=True)
    (out / "memory").mkdir(exist_ok=True)
    script = (
        'set -eu\nROOT=%s\nOUT=%s\nENV_FILE=%s/.env\n' % (tmp_path, out, tmp_path)
        + re.search(r'^SYNAPSE_VOLUMES=.*\nLANGFUSE_VOLUMES=.*$', TEXT, re.M).group(0) + "\n"
        + fn("data_dir", "reset() {") + fn("reset", "status() {")
        + 'down() { echo DOWN; }\ncompose() { echo "compose $*" >> "%s"; }\nreset %s\n' % (log, args)
    )
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}
    if stdin is None:
        r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL)
    else:
        # pty.fork gives the child a controlling terminal, which is what /dev/tty needs; stdout and stderr both land in the pty
        pid, master = pty.fork()
        if pid == 0:
            os.execvpe("sh", ["sh", "-c", script], env)
        time.sleep(1)  # type the line once the child waits for it
        os.write(master, stdin.encode())
        buf = b""
        while True:
            try:
                d = os.read(master, 4096)
            except OSError:
                break
            if not d:
                break
            buf += d
        _, status = os.waitpid(pid, 0)
        os.close(master)
        out_text = buf.decode().replace("\r", "")
        r = subprocess.CompletedProcess("sh", os.waitstatus_to_exitcode(status), out_text, out_text)
    calls = log.read_text().splitlines() if log.exists() else []
    return r, calls, out


ALL = ["synapse_" + v for v in re.search(r'^SYNAPSE_VOLUMES="(.*)"$', TEXT, re.M).group(1).split()]
ALL_LF = ["synapse_" + v for v in LF]


def test_reset_removes_synapse_volumes_by_name_never_langfuse(tmp_path):
    r, calls, out = harness(tmp_path, "--yes", existing=ALL + ALL_LF)
    assert r.returncode == 0, r.stderr
    removed = [c.split()[-1] for c in calls if c.startswith("volume rm")]
    assert sorted(removed) == sorted(ALL)
    assert not any("langfuse" in c for c in calls)
    assert not any("prune" in c or "--volumes" in c or " -v" in c for c in calls)
    assert not (out / "callstate").exists()  # its data folders still go


def test_wipe_without_a_terminal_does_nothing(tmp_path):
    r, calls, out = harness(tmp_path, "--yes --wipe-langfuse-instance", existing=ALL + ALL_LF)
    assert r.returncode != 0 and "not a terminal" in r.stderr
    assert calls == [] and (out / "callstate").exists()


def test_wipe_wrong_phrase_does_nothing_but_lists_tenants(tmp_path):
    r, calls, out = harness(tmp_path, "--yes --wipe-langfuse-instance", stdin="wipe\n", existing=ALL + ALL_LF)
    assert r.returncode != 0 and "sibling project / sibling_agent" in r.stdout and "nothing changed" in r.stdout
    assert not any(c.startswith("volume rm") for c in calls) and (out / "callstate").exists()


def test_wipe_with_phrase_removes_langfuse_volumes_by_name(tmp_path):
    r, calls, _ = harness(tmp_path, "--yes --wipe-langfuse-instance", stdin="WIPE-ALL-TENANTS\n", existing=ALL + ALL_LF)
    assert r.returncode == 0, r.stderr
    assert {c.split()[-1] for c in calls if c.startswith("volume rm")} == set(ALL + ALL_LF)
    assert not any("prune" in c for c in calls)


def test_wipe_unreachable_langfuse_is_said(tmp_path):
    r, calls, _ = harness(tmp_path, "--yes --wipe-langfuse-instance", stdin="no\n", exec_fails=True)
    assert "not reachable" in r.stdout


def test_down_refuses_volume_flags_before_any_work(tmp_path):
    b = tmp_path / "bin"; b.mkdir()
    (b / "podman").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/podman.log"\n'); (b / "podman").chmod(0o755)
    (tmp_path / "scripts").mkdir()  # a copy, so the secrets the dispatch makes first land in tmp_path, not the repo
    stack = tmp_path / "scripts" / "stack.sh"
    stack.write_text(TEXT)
    (tmp_path / "scripts" / "audit_verify.py").symlink_to(ROOT / "scripts" / "audit_verify.py")
    (tmp_path / ".venv").symlink_to(sys.prefix)  # the key helpers run .venv/bin/python
    env = {**os.environ, "PATH": f"{b}:{os.environ['PATH']}", "STACK_CONFIRM_DESTROY": "1"}
    for flag in ("-v", "--volumes", "-fv", "--volumes=x"):
        r = subprocess.run(["sh", str(stack), "down", flag], capture_output=True, text=True, timeout=30, env=env)
        assert r.returncode != 0 and "never removes volumes" in r.stderr
    r = subprocess.run(["sh", str(stack), "reset", "--yes", "--wipe-langfuse-instance"], capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode != 0 and "not a terminal" in r.stderr
    assert not (tmp_path / "podman.log").exists()


def test_help_warns_about_prune(tmp_path):
    r = subprocess.run(["sh", str(STACK)], capture_output=True, text=True, timeout=30)
    assert "podman volume prune" in r.stderr and "STOPPED" in r.stderr


def test_script_never_prunes_or_passes_volumes_to_compose():
    code = "\n".join(l for l in TEXT.splitlines() if not l.lstrip().startswith("#") and "echo" not in l)
    assert not re.search(r"prune|--volumes|down\s+-v", code)


def test_mtls_proof_project_is_not_the_real_stack():
    text = (ROOT / "scripts" / "prove_mtls_compose.py").read_text()
    assert re.search(r'^PROJECT = "(?!synapse")', text, re.M) and 'assert PROJECT != "synapse"' in text
