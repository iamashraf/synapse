import fcntl
import json
import os
import re
from pathlib import Path

import pytest

from synapse.recovery import execute
from synapse.recovery.execute import Outcome, pinned_flags, recover
from synapse.recovery.policy import ALLOWED, PolicyState
from scan_roots import DEPLOY, scan

PINNED = {"STACK_MTLS": "1", "STACK_OTEL": "1"}
SECRET = "s3cr3t-value"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Fake:
    """Healthy after `healthy_after` s of clock time past the recreate; env names switch to `after_env`."""

    def __init__(self, clock, healthy_after=6, precheck=0, recreate=0, before=("A", "B"), after=("A", "B"), mounts=("/s:/d", "/s:/d"),
                 absent_before=False):
        self.clock, self.healthy_after, self.codes = clock, healthy_after, {"precheck": precheck, "recreate": recreate}
        self.env = {"before": before, "after": after}
        self.mounts, self.absent_before = {"before": mounts[0], "after": mounts[1]}, absent_before
        self.calls, self.recreated_at, self.stack_calls = [], None, []
        self.stderr = "failed to connect to the docker API"

    def run(self, argv, timeout, env=None, pass_fds=(), err=None):
        self.calls.append(argv)
        if "scripts/stack.sh" in argv:
            verb = argv[argv.index("scripts/stack.sh") + 1]
            self.stack_calls.append((verb, env, pass_fds))
            if verb == "recreate":
                self.recreated_at = self.clock()
            if self.codes[verb] and err is not None:
                err.append(self.stderr.strip().splitlines()[-1])
            return self.codes[verb], "refused: x" if self.codes[verb] else "ok"
        gone = self.absent_before and self.recreated_at is None
        if argv[:3] == ["podman", "ps", "-a"]:
            return 0, json.dumps([] if gone else [{"Names": ["synapse-knowledge-1"], "State": "running"}])
        if argv[:2] == ["podman", "inspect"]:
            if gone:
                return 0, "[]"
            up = self.recreated_at is not None and self.clock() - self.recreated_at >= self.healthy_after
            side = "after" if self.recreated_at is not None else "before"
            src, dst = self.mounts[side].split(":")
            return 0, json.dumps([{"Name": "synapse-knowledge-1", "RestartCount": 0, "Image": "sha256:i", "HostConfig": {"NetworkMode": "n"},
                                   "Mounts": [{"Source": src, "Destination": dst}],
                                   "State": {"Status": "running", "Health": {"Status": "healthy" if up or self.recreated_at is None else "starting"}},
                                   "Config": {"Env": [f"{n}={SECRET}" for n in self.env[side]]}}])
        raise AssertionError(argv)

    def verbs(self):
        return [v for v, _, _ in self.stack_calls]


@pytest.fixture
def lock(tmp_path):
    return tmp_path / "recover.lock"


def go(fake, clock, lock, service="knowledge", dry_run=False, state_path=None):
    return recover(fake, service, dry_run, lock, PINNED, clock, clock.sleep, state_path)


def test_success(lock):
    c = Clock()
    f = Fake(c)
    out = go(f, c, lock)
    assert out == Outcome(True, 6, None, False)
    assert f.verbs() == ["precheck", "recreate"]


def test_service_not_allowed_runs_nothing(lock):
    c = Clock()
    f = Fake(c)
    assert go(f, c, lock, "langfuse") == Outcome(False, 0, "service_not_allowed", False)
    assert f.calls == []


def test_precheck_refusal_stops(lock):
    c = Clock()
    f = Fake(c, precheck=1)
    assert go(f, c, lock) == Outcome(False, 0, "precheck_refused", False)
    assert f.verbs() == ["precheck"]


def test_dry_run_only_precheck(lock):
    c = Clock()
    f = Fake(c)
    assert go(f, c, lock, dry_run=True) == Outcome(True, 0, None, False)
    assert f.verbs() == ["precheck"]


def test_env_is_pinned_only_with_path_and_home_and_never_in_argv(lock, monkeypatch):
    monkeypatch.delenv("TMPDIR", raising=False)
    c = Clock()
    f = Fake(c)
    go(f, c, lock)
    argv = next(a for a in f.calls if "recreate" in a)
    assert argv == ["scripts/stack.sh", "recreate", "knowledge"]
    (_, env, _) = next(x for x in f.stack_calls if x[0] == "recreate")
    assert set(env) == {"PATH", "HOME", *PINNED}


def test_tmpdir_passes_through_when_set(lock, monkeypatch):
    monkeypatch.setenv("TMPDIR", "/var/folders/x/T/")
    c = Clock()
    f = Fake(c)
    go(f, c, lock)
    for verb in ("precheck", "recreate"):
        (_, env, _) = next(x for x in f.stack_calls if x[0] == verb)
        assert set(env) == {"PATH", "HOME", "TMPDIR", *PINNED} and env["TMPDIR"] == "/var/folders/x/T/"


@pytest.mark.parametrize("verb,kw", [("recreate", {"recreate": 3}), ("precheck", {"precheck": 3})])
def test_a_failed_stack_call_logs_one_line_with_code_and_hidden_values(lock, caplog, verb, kw):
    caplog.set_level("INFO", logger="synapse.recovery")
    c = Clock()
    f = Fake(c, **kw)
    f.stderr = "noise\nfailed to connect TOKEN=" + SECRET + " X='a b' " + "z" * 300 + "\n\n"
    go(f, c, lock)
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("synapse.recovery") and f"{verb} of knowledge failed, exit" in r.getMessage()]
    assert len(lines) == 1
    assert "exit 3" in lines[0] and "TOKEN=<hidden>" in lines[0] and "X=<hidden>" in lines[0]
    assert SECRET not in caplog.text and "a b" not in caplog.text and "noise" not in caplog.text
    assert len(lines[0].split(": ", 1)[1]) <= 200


def test_not_healthy_in_120s_holds(lock):
    c = Clock()
    f = Fake(c, healthy_after=10_000)
    out = go(f, c, lock)
    assert (out.ok, out.error, out.held) == (False, "recovery_failed", True)
    assert 120 <= out.seconds < 130


def test_recreate_failure_holds(lock):
    c = Clock()
    out = go(Fake(c, recreate=1), c, lock)
    assert (out.ok, out.error, out.held) == (False, "recovery_failed", True)


def test_posture_mismatch_holds_and_leaks_no_values(lock, caplog):
    c = Clock()
    out = go(Fake(c, after=("A",)), c, lock)
    assert (out.ok, out.error, out.held) == (False, "posture_mismatch", True)
    assert SECRET not in repr(out) + caplog.text


def test_busy_runs_nothing(lock):
    c = Clock()
    f = Fake(c)
    with open(lock, "w") as h:
        fcntl.flock(h, fcntl.LOCK_EX)
        assert go(f, c, lock) == Outcome(False, 0, "busy", False)
    assert f.calls == []


def test_lock_released_after_failure(lock):
    c = Clock()
    go(Fake(c, precheck=1), c, lock)
    assert go(Fake(c), c, lock).ok


def test_a_child_that_outlives_the_gate_keeps_the_lock(lock):
    c = Clock()
    held = []

    class Child(Fake):
        def run(self, argv, timeout, env=None, pass_fds=(), err=None):
            if "recreate" in argv:
                assert pass_fds
                held.append(os.dup(pass_fds[0]))  # what the stack.sh child inherits
                with open(lock, "a") as other, pytest.raises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return super().run(argv, timeout, env, pass_fds, err)

    assert go(Child(c), c, lock).ok
    with open(lock, "a") as other:
        with pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(held.pop())
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_both_stack_calls_get_the_lock_fd(lock):
    c = Clock()
    f = Fake(c)
    go(f, c, lock)
    assert all(len(fds) == 1 for _, _, fds in f.stack_calls)


def test_mount_change_is_a_posture_mismatch(lock):
    c = Clock()
    out = go(Fake(c, mounts=("/s:/d", "/other:/d")), c, lock)
    assert (out.ok, out.error, out.held) == (False, "posture_mismatch", True)


def test_absent_before_compares_against_the_last_healthy_posture(lock, tmp_path):
    c = Clock()
    path = tmp_path / "state.json"
    PolicyState.load(path).set_posture("knowledge", {"env": ["A", "B"], "mounts": ["/s:/d"], "network": "n", "image": "sha256:i"})
    assert go(Fake(c, absent_before=True), c, lock, state_path=path).ok
    PolicyState.load(path).set_posture("knowledge", {"env": ["A", "B", "C"], "mounts": ["/s:/d"], "network": "n", "image": "sha256:i"})
    out = go(Fake(c, absent_before=True), c, lock, state_path=path)
    assert (out.ok, out.error, out.held) == (False, "posture_mismatch", True)


@pytest.mark.parametrize("with_state", [False, True])
def test_absent_without_a_baseline_refuses_before_any_recreate(lock, tmp_path, with_state):
    c = Clock()
    f = Fake(c, absent_before=True)
    out = go(f, c, lock, state_path=tmp_path / "state.json" if with_state else None)
    assert (out.ok, out.seconds, out.error, out.held) == (False, 0, "no_baseline", True)
    assert f.verbs() == ["precheck"]


def test_dry_run_needs_no_baseline(lock):
    c = Clock()
    assert go(Fake(c, absent_before=True), c, lock, dry_run=True).ok


def test_choice_snapshot_copies_only_choice_files_and_never_writes_back(tmp_path):
    src, dst = tmp_path / "stack", tmp_path / "gate/choices"
    src.mkdir()
    (src / "choice.STACK_OTEL").write_text("1")
    (src / "other.txt").write_text("x")
    dst.mkdir(parents=True)
    (dst / "choice.STALE").write_text("1")
    execute.snapshot_choices(src, dst)
    assert [p.name for p in dst.iterdir()] == ["choice.STACK_OTEL"] and (dst / "choice.STACK_OTEL").read_text() == "1"
    (dst / "choice.STACK_OTEL").write_text("0")
    assert (src / "choice.STACK_OTEL").read_text() == "1"


def test_choice_snapshot_skips_symlinks_and_values_stack_sh_does_not_accept(tmp_path):
    src, dst = tmp_path / "stack", tmp_path / "choices"
    src.mkdir()
    (src / "choice.STACK_OTEL").write_text("1\n")
    (src / "choice.SYNAPSE_MODEL_PROFILE").write_text("local")
    (src / "choice.STACK_DEMO").symlink_to("/etc/hosts")
    (src / "choice.STACK_MCP").write_text("1; rm -rf x")
    (src / "choice.STACK_QUIC").write_text("2")
    execute.snapshot_choices(src, dst)
    assert sorted(p.name for p in dst.iterdir()) == ["choice.STACK_OTEL", "choice.SYNAPSE_MODEL_PROFILE"]


def test_choice_snapshot_refuses_its_own_copy_as_the_source(tmp_path):
    d = tmp_path / "choices"
    d.mkdir()
    (d / "choice.STACK_OTEL").write_text("1")
    with pytest.raises(ValueError, match="own copy"):
        execute.snapshot_choices(d, d)
    assert (d / "choice.STACK_OTEL").read_text() == "1"


def test_every_recover_takes_a_fresh_choice_snapshot_under_the_lock(lock, tmp_path):
    src, dst = tmp_path / "stack", tmp_path / "choices"
    src.mkdir()
    (src / "choice.STACK_OTEL").write_text("1")
    c = Clock()
    go_args = (Fake(c), "knowledge", True, lock, PINNED, c, c.sleep, None)
    recover(*go_args, choices=(src, dst))
    (src / "choice.STACK_OTEL").write_text("0")
    recover(*go_args, choices=(src, dst))
    assert (dst / "choice.STACK_OTEL").read_text() == "0"


def test_choice_snapshot_of_a_missing_folder_is_empty(tmp_path):
    execute.snapshot_choices(tmp_path / "nope", tmp_path / "d")
    assert list((tmp_path / "d").iterdir()) == []


# stack.sh reads these in a way the gate neither pins nor may pin, and why.
NOT_PINNED = {"STACK_CONFIRM_DESTROY": "destroys state", "STACK_CHOICE_DIR": "the gate sets its own private copy",
              "RECREATE_PRECHECK": "set by stack.sh precheck itself", "SYNAPSE_REFUSE_RC": "internal exit code",
              "SYNAPSE_REQUIRE_INIT": "only refuses on a missing .venv", "VAR": "shell loop placeholder", "N": "shell loop placeholder",
              "KNOWLEDGE_SYNC_ALLOW_SUPERSEDE": "a human per-run flag of ingest-bank, off unless set in the caller's shell",
              "STT_PROMPT_SHIM": "an opt-in flag for the speech-prompt clip check, 0 unless set in the caller's shell"}


def test_every_variable_stack_sh_reads_is_pinned_or_explicitly_not():
    text = (Path(__file__).resolve().parent.parent / "scripts/stack.sh").read_text()
    read = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)[-:=?]", text))
    assert read - set(execute.FLAGS) - set(NOT_PINNED) == set()


def test_every_compose_variable_of_an_allowed_service_is_pinned_or_explicitly_not():
    for service in ALLOWED:
        for f in scan(DEPLOY, "compose*.yaml", 16, recursive=False):
            block = re.search(rf"^  {service}:\n(.*?)(?=^  \S|\Z)", f.read_text(), re.S | re.M)
            read = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", block.group(1))) if block else set()
            assert read - set(execute.FLAGS) - set(NOT_PINNED) == set(), f.name


def test_pinned_flags_carry_the_paths_and_project_stack_sh_reads():
    env = {"STACK_MTLS": "1", "KNOWLEDGE_CORPUS_DIR": "/c", "SYNAPSE_PKI_DIR": "/p", "COMPOSE_PROJECT": "x"}
    assert pinned_flags(env) == env


def test_allowed_constant():
    assert ALLOWED == ("knowledge",)


def test_pinned_flags_reads_stack_flags_only():
    env = {"STACK_MTLS": "1", "STACK_OTEL": "1", "STACK_QUIC": "0", "PATH": "/x", "STACK_CONFIRM_DESTROY": "1", "SECRET": SECRET}
    assert pinned_flags(env) == {"STACK_MTLS": "1", "STACK_OTEL": "1", "STACK_QUIC": "0"}


@pytest.mark.parametrize("env", [{}, {"STACK_MTLS": "0"}])
def test_pinned_flags_requires_mtls(env):
    with pytest.raises(ValueError, match="STACK_MTLS"):
        pinned_flags(env)
