"""scripts/check_docs_commands.sh against a small repo: it passes a true doc and names each way a fresh clone can disagree with the doc."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_docs_commands.sh"
DOC = "Run `scripts/seed list`.\n\n```sh\nscripts/stack.sh up\nSTACK_DEMO=1 .venv/bin/python -m synapse.thing --x\nscripts/seed a --check\n```\n"
SEED = """#!/bin/sh
# flags: --check --dry-run
case "$1" in list) echo "a  S  needs: -  the only one"; exit 0 ;; esac
case "$(cat scripts/mode)" in
  crash) exit 1 ;;
  trace) echo "Traceback (most recent call last):"; exit 2 ;;
  write) mkdir -p results && echo x > results/leftover; exit 3 ;;
  missing) echo "run first: scripts/seed x" >&2; exit 2 ;;
esac
exit 0
"""


def make_repo(path: Path, doc=DOC, mode="ok") -> Path:
    files = {"setup-with-cloud-profile.md": doc, "scripts/seed": SEED, "scripts/mode": mode, "scripts/stack.sh": "case $1 in\n  up) :;;\nesac\n",
             "synapse/__init__.py": "", "synapse/thing.py": "", "synapse/seeding/__init__.py": "", "synapse/seeding/registry.py": 'ORDER = ("a",)\n',
             ".gitignore": "results/\n"}
    for name, text in files.items():
        f = path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    (path / "scripts" / "seed").chmod(0o755)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(path), *cmd], check=True, env=env)
    return path


def check(repo, tmp_path):
    r = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, timeout=120, env={**os.environ, "CHECK_REPO": str(repo), "TMPDIR": str(tmp_path)})
    return r.returncode, r.stdout + r.stderr


def test_a_true_doc_and_quiet_dry_runs_pass(tmp_path):
    assert check(make_repo(tmp_path / "r"), tmp_path) == (0, "docs commands ok\n")


def test_a_missing_prerequisite_exit_2_and_drift_exit_3_are_allowed(tmp_path):
    assert check(make_repo(tmp_path / "r", mode="missing"), tmp_path)[0] == 0


@pytest.mark.parametrize("doc,why", [
    (DOC + "`scripts/gone.sh`\n", "scripts/gone.sh does not exist"),
    (DOC + "`scripts/stack.sh vanish`\n", "scripts/stack.sh has no command vanish"),
    (DOC + "`scripts/seed nothing --check`\n", "scripts/seed has no construct nothing"),
    (DOC + "`python -m synapse.nowhere`\n", "module synapse.nowhere does not exist"),
])
def test_a_command_the_doc_names_but_the_clone_lacks_fails(tmp_path, doc, why):
    rc, out = check(make_repo(tmp_path / "r", doc=doc), tmp_path)
    assert rc == 1 and why in out


@pytest.mark.parametrize("mode,why", [("crash", "exited 1"), ("trace", "printed a traceback"), ("write", "left files behind")])
def test_a_dry_run_that_fails_or_writes_fails_the_check(tmp_path, mode, why):
    rc, out = check(make_repo(tmp_path / "r", mode=mode), tmp_path)
    assert rc == 1 and why in out


def test_this_repos_own_doc_passes():
    r = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, timeout=300)
    assert (r.returncode, r.stdout) == (0, "docs commands ok\n"), r.stdout + r.stderr
