"""Runs one guarded recreate: precheck, recreate with the pinned stack flags, wait for healthy, compare the value-free posture."""
import fcntl
import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from synapse.recovery import health
from synapse.recovery.health import Runner
from synapse.recovery.policy import ALLOWED, PolicyState

log = logging.getLogger(__name__)

HEALTHY_WAIT_S = 120
POLL_S = 3
PRECHECK_TIMEOUT_S = 60.0
RECREATE_TIMEOUT_S = 300.0
# Every variable stack.sh reads for `up`, `recreate` and `precheck` that changes overlays, transport, paths or models; `env -i` would drop each one.
# A test lists what stack.sh reads and fails on a variable that is neither here nor deliberately left out.
FLAGS = ("STACK_MTLS", "STACK_OTEL", "STACK_OTEL_ENDPOINT", "STACK_LANGFUSE", "STACK_LANGFUSE_HOST", "AGENT_REPLICAS", "STACK_DEMO", "STACK_TTS_MLX", "STACK_QUIC", "STACK_MCP",
         "STACK_CONSOLE_TLS", "STUDIO_USE_ANT_LOGIN", "SYNAPSE_MODEL_PROFILE", "SYNAPSE_PKI_DIR", "SYNAPSE_TEST_POSTURE",
         "SYNAPSE_RELEASE", "KNOWLEDGE_CORPUS_DIR", "COMPOSE_PROJECT", "STORE_BACKEND", "FLOW_EXEC", "CONSOLE_TRACE_URL",
         "AUDIT_KEYS", "SDK_DIST", "STT_MODEL", "STT_BASE", "TTS_MLX_MODEL", "KNOWLEDGE_TIMEOUT_S")


_CHOICE_VALUE = re.compile(r"(0|1|cloud|local)")  # the only values stack.sh's remember_choices accepts


@dataclass(frozen=True)
class Outcome:
    ok: bool
    seconds: int
    error: str | None
    held: bool


def pinned_flags(environ: Mapping[str, str]) -> dict[str, str]:
    if environ.get("STACK_MTLS") != "1":
        raise ValueError("recovery gate needs STACK_MTLS=1: a recreate without mTLS would drop the posture")
    return {k: environ[k] for k in FLAGS if k in environ}


def snapshot_choices(src: Path, dst: Path) -> None:
    """A private copy of the owner's remembered stack choices: stack.sh writes them on recreate and precheck, and must not write the owner's."""
    src, dst = Path(src), Path(dst)
    if src.resolve() == dst.resolve():
        raise ValueError("STACK_CHOICE_DIR is the gate's own copy folder: point it at the owner's choices or unset it")
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    for f in src.glob("choice.*"):
        # A symlink or a free-form value would be exported by stack.sh unchecked.
        if f.is_file() and not f.is_symlink() and _CHOICE_VALUE.fullmatch(f.read_text().strip()):
            shutil.copyfile(f, dst / f.name)


_ASSIGNMENT = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)=(?:\"[^\"]*\"|'[^']*'|\S*)")
_TAIL_MAX = 200


def stack_env(pinned_env: Mapping[str, str]) -> dict[str, str]:
    """The child environment, replaced whole like `env -i`. TMPDIR is a path, not a secret: on macOS podman finds its machine API socket under it."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    if "TMPDIR" in os.environ:
        env["TMPDIR"] = os.environ["TMPDIR"]
    return {**env, **pinned_env}


def describe_failure(code: int, err: list[str]) -> str:
    """Exit code plus the last stderr line, with every `KEY=value` reduced to `KEY=<hidden>` and the whole cut to 200 characters."""
    tail = _ASSIGNMENT.sub(lambda m: f"{m[1]}=<hidden>", err[-1] if err else "")
    return f"exit {code}: {tail[:_TAIL_MAX]}"


def _stack(runner: Runner, verb: str, service: str, pinned_env: Mapping[str, str], timeout: float, lock_fd: int) -> bool:
    # The environment travels outside argv; request data never reaches either.
    err: list[str] = []
    try:
        # The child inherits the lock, so it outlives a gate crash for as long as the recreate runs.
        code, _ = runner.run(["scripts/stack.sh", verb, service], timeout, env=stack_env(pinned_env), pass_fds=(lock_fd,), err=err)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if code != 0:
        log.warning("%s of %s failed, %s", verb, service, describe_failure(code, err))
    return code == 0


def _posture(runner: Runner, service: str) -> dict | None:
    detail = health._json(health._run(runner, ["podman", "inspect", health._container(service)]))
    return health.posture_of(detail[0]) if isinstance(detail, list) and detail and isinstance(detail[0], dict) else None


def _baseline(state_path: Path | None, service: str) -> dict | None:
    return PolicyState.load(state_path).postures.get(service) if state_path else None


def _wait_healthy(runner: Runner, service: str, clock: Callable[[], float], sleep: Callable[[float], None]) -> bool:
    start = clock()
    while True:
        if health._rows(runner)[service]["health"] == "healthy":
            return True
        if clock() - start >= HEALTHY_WAIT_S:
            return False
        sleep(POLL_S)


def recover(runner: Runner, service: str, dry_run: bool, lock_path: Path, pinned_env: Mapping[str, str],
            clock: Callable[[], float], sleep: Callable[[float], None] = time.sleep, state_path: Path | None = None,
            choices: tuple[Path, Path] | None = None) -> Outcome:
    if service not in ALLOWED:
        return Outcome(False, 0, "service_not_allowed", False)
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # No explicit unlock: closing drops our hold, and a stack.sh child that still has the fd keeps the lock.
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return Outcome(False, 0, "busy", False)
        if choices:  # the owner may have changed a choice since the gate started
            snapshot_choices(*choices)
        return _recover(runner, service, dry_run, pinned_env, clock, sleep, lock.fileno(), state_path)


def _recover(runner, service, dry_run, pinned_env, clock, sleep, lock_fd, state_path) -> Outcome:
    if not _stack(runner, "precheck", service, pinned_env, PRECHECK_TIMEOUT_S, lock_fd):
        return Outcome(False, 0, "precheck_refused", False)
    if dry_run:
        return Outcome(True, 0, None, False)
    # An absent container has no posture to read, so the last healthy one stands in; without either the recreate is refused.
    before = _posture(runner, service) or _baseline(state_path, service)
    if before is None:
        log.warning("recovery of %s refused: no posture to compare against", service)
        return Outcome(False, 0, "no_baseline", True)
    started = clock()
    if (not _stack(runner, "recreate", service, pinned_env, RECREATE_TIMEOUT_S, lock_fd)
            or not _wait_healthy(runner, service, clock, sleep)):
        log.warning("recovery of %s failed", service)
        return Outcome(False, int(clock() - started), "recovery_failed", True)
    after = _posture(runner, service)
    seconds = int(clock() - started)
    if after != before:
        log.warning("recovery of %s changed its posture: %s", service,
                    sorted(k for k in before if (after or {}).get(k) != before[k]) or "unreadable")
        return Outcome(False, seconds, "posture_mismatch", True)
    return Outcome(True, seconds, None, False)
