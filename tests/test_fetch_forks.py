"""scripts/fetch_forks.sh against local repositories as the remotes and a fake pnpm: pins, idempotence, refusals, the SDK build. Needs no network."""
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")  # runs the operator scripts

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fetch_forks.sh"
FORKS = ("livekit-quic", "moqtransport-quic", "client-sdk-js")


def git(d, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


def commit(d, text):
    (d / "f").write_text(text)
    git(d, "add", "f")
    git(d, "commit", "-qm", text)
    return git(d, "rev-parse", "HEAD")


@pytest.fixture
def forks(tmp_path):
    """Three remotes with one commit each, a manifest pinning them, a checkout folder G and a pnpm that logs instead of building."""
    pins = {}
    for n in FORKS:
        d = tmp_path / "remotes" / n
        d.mkdir(parents=True)
        git(d, "init", "-q", "-b", "main")
        pins[n] = commit(d, "one")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "pnpm").write_text(f'#!/bin/sh\necho "$PWD $*" >> "{tmp_path}/pnpm.log"\n[ "$1" = build ] && mkdir -p dist\nexit 0\n')
    (bin_ / "pnpm").chmod(0o755)
    (tmp_path / "G").mkdir()
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "G": str(tmp_path / "G"), "VENDOR_DIR": str(tmp_path / "V"), "PYTHON": sys.executable, "MANIFEST": str(tmp_path / "manifest.toml")}

    def write_manifest():
        (tmp_path / "manifest.toml").write_text("".join(
            f'[[build]]\nname = "{n}"\ncontext = "~/github_space/{n}"\nremote = "{tmp_path / "remotes" / n}"\ncommit = "{pins[n]}"\n\n' for n in FORKS))
    write_manifest()
    return tmp_path, env, pins, write_manifest


def fetch(env):
    return subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60)


def test_clones_each_fork_shallow_at_its_pin_and_builds_the_sdk_once(forks):
    tmp, env, pins, _ = forks
    r = fetch(env)
    assert r.returncode == 0, r.stderr
    for n in FORKS:
        d = tmp / ("V" if n == "client-sdk-js" else "G") / n  # the SDK checkout lives under VENDOR_DIR
        assert git(d, "rev-parse", "HEAD") == pins[n] and git(d, "rev-parse", "--is-shallow-repository") == "true"
    log = (tmp / "pnpm.log").read_text().splitlines()
    sdk = str((tmp / "V" / "client-sdk-js").resolve())  # pnpm ran inside the SDK checkout
    assert [ln.split(" ", 1) for ln in log] == [[sdk, "install --frozen-lockfile"], [sdk, "build"]]
    assert fetch(env).returncode == 0 and len((tmp / "pnpm.log").read_text().splitlines()) == 2  # idempotent: dist exists, nothing rebuilt


def test_moves_a_checkout_to_a_new_pin_and_refuses_local_changes_and_foreign_origins(forks):
    tmp, env, pins, write_manifest = forks
    assert fetch(env).returncode == 0
    new = commit(tmp / "remotes" / "livekit-quic", "two")
    pins["livekit-quic"] = new
    write_manifest()
    d = tmp / "G" / "livekit-quic"
    (d / "f").write_text("edited")  # a tracked file with local changes
    r = fetch(env)
    assert r.returncode == 1 and "local changes" in r.stderr and git(d, "rev-parse", "HEAD") != new
    git(d, "checkout", "-q", "f")
    assert fetch(env).returncode == 0 and git(d, "rev-parse", "HEAD") == new
    git(d, "remote", "set-url", "origin", "https://example.invalid/other")
    r = fetch(env)
    assert r.returncode == 1 and "is not a clone of" in r.stderr


def test_refuses_a_folder_that_is_not_a_checkout_and_a_missing_pnpm(forks):
    tmp, env, _, _ = forks
    (tmp / "G" / "moqtransport-quic").mkdir()
    (tmp / "G" / "moqtransport-quic" / "keep").write_text("x")
    r = fetch(env)
    assert r.returncode == 1 and "not a git checkout" in r.stderr
    (tmp / "G" / "moqtransport-quic" / "keep").unlink()
    r = fetch({**env, "PATH": "/usr/bin:/bin"})
    assert r.returncode == 1 and "pnpm not found" in r.stderr


def test_the_manifest_pins_the_three_forks_the_stack_builds_from():
    builds = {e["name"]: e for e in tomllib.loads((ROOT / "deploy/manifest.toml").read_text())["build"] if "commit" in e}
    assert set(builds) == {"livekit-server", "moqtransport", "client-sdk-js"}
    for e in builds.values():
        assert re.fullmatch(r"[0-9a-f]{40}", e["commit"]) and e["remote"].startswith("https://github.com/iamashraf/") and e["context"].startswith("~/github_space/")
    assert {e["context"].rsplit("/", 1)[-1] for e in builds.values()} == set(FORKS)


def test_a_new_sdk_pin_rebuilds_the_stale_dist(forks):
    tmp, env, pins, write_manifest = forks
    assert fetch(env).returncode == 0
    pins["client-sdk-js"] = commit(tmp / "remotes" / "client-sdk-js", "two")
    write_manifest()
    assert fetch(env).returncode == 0
    log = (tmp / "pnpm.log").read_text().splitlines()
    assert [ln.split(" ", 1)[1] for ln in log] == ["install --frozen-lockfile", "build"] * 2
    assert (tmp / "V" / "client-sdk-js" / "dist" / ".commit").read_text().strip() == pins["client-sdk-js"]
