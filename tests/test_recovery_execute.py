import fcntl
import json

import pytest

from synapse.recovery import execute
from synapse.recovery.execute import Outcome, pinned_flags, recover
from synapse.recovery.policy import ALLOWED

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

    def __init__(self, clock, healthy_after=6, precheck=0, recreate=0, before=("A", "B"), after=("A", "B")):
        self.clock, self.healthy_after, self.codes = clock, healthy_after, {"precheck": precheck, "recreate": recreate}
        self.env = {"before": before, "after": after}
        self.calls, self.recreated_at = [], None

    def run(self, argv, timeout):
        self.calls.append(argv)
        if "scripts/stack.sh" in argv:
            verb = argv[argv.index("scripts/stack.sh") + 1]
            if verb == "recreate":
                self.recreated_at = self.clock()
            return self.codes[verb], "refused: x" if self.codes[verb] else "ok"
        if argv[:3] == ["podman", "ps", "-a"]:
            return 0, json.dumps([{"Names": ["synapse-knowledge-1"], "State": "running"}])
        if argv[:2] == ["podman", "inspect"]:
            up = self.recreated_at is not None and self.clock() - self.recreated_at >= self.healthy_after
            names = self.env["after" if self.recreated_at is not None else "before"]
            return 0, json.dumps([{"Name": "synapse-knowledge-1", "RestartCount": 0,
                                   "State": {"Status": "running", "Health": {"Status": "healthy" if up or self.recreated_at is None else "starting"}},
                                   "Config": {"Env": [f"{n}={SECRET}" for n in names]}}])
        raise AssertionError(argv)

    def verbs(self):
        return [a[a.index("scripts/stack.sh") + 1] for a in self.calls if "scripts/stack.sh" in a]


@pytest.fixture
def lock(tmp_path):
    return tmp_path / "recover.lock"


def go(fake, clock, lock, service="knowledge", dry_run=False):
    return recover(fake, service, dry_run, lock, PINNED, clock, clock.sleep)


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


def test_env_is_pinned_only_with_path_and_home(lock):
    c = Clock()
    f = Fake(c)
    go(f, c, lock)
    argv = next(a for a in f.calls if "recreate" in a)
    assert argv[:2] == ["env", "-i"]
    pairs = {a.split("=", 1)[0] for a in argv[2:argv.index("scripts/stack.sh")]}
    assert pairs == {"PATH", "HOME", *PINNED}
    assert argv[-2:] == ["recreate", "knowledge"]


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


def test_allowed_constant():
    assert ALLOWED == ("knowledge",)


def test_pinned_flags_reads_stack_flags_only():
    env = {"STACK_MTLS": "1", "STACK_OTEL": "1", "STACK_QUIC": "0", "PATH": "/x", "STACK_CONFIRM_DESTROY": "1", "SECRET": SECRET}
    assert pinned_flags(env) == {"STACK_MTLS": "1", "STACK_OTEL": "1", "STACK_QUIC": "0"}


@pytest.mark.parametrize("env", [{}, {"STACK_MTLS": "0"}])
def test_pinned_flags_requires_mtls(env):
    with pytest.raises(ValueError, match="STACK_MTLS"):
        pinned_flags(env)
