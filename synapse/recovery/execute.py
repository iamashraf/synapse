"""Runs one guarded recreate: precheck, recreate with the pinned stack flags, wait for healthy, compare env names."""
import fcntl
import logging
import os
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from synapse.recovery import health
from synapse.recovery.health import Runner
from synapse.recovery.policy import ALLOWED

log = logging.getLogger(__name__)

HEALTHY_WAIT_S = 120
POLL_S = 3
PRECHECK_TIMEOUT_S = 60.0
RECREATE_TIMEOUT_S = 300.0
# Every flag stack.sh `up` and `recreate` honour that changes overlays or transport; a recreate without one drops it.
FLAGS = ("STACK_MTLS", "STACK_OTEL", "STACK_OTEL_ENDPOINT", "STACK_DEMO", "STACK_TTS_MLX", "STACK_QUIC", "STACK_MCP",
         "STACK_CONSOLE_TLS", "STUDIO_USE_ANT_LOGIN")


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


def _stack(runner: Runner, verb: str, service: str, pinned_env: Mapping[str, str], timeout: float) -> bool:
    # Runner takes no env, so `env -i` carries the pinned flags; request data never reaches the argv.
    base = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    argv = ["env", "-i", *(f"{k}={v}" for k, v in {**base, **pinned_env}.items()), "scripts/stack.sh", verb, service]
    try:
        code, _ = runner.run(argv, timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return code == 0


def _env_names(runner: Runner, service: str) -> frozenset[str] | None:
    """Variable names only; the values are never read into a variable."""
    out = health._run(runner, ["podman", "inspect", health._container(service)])
    detail = health._json(out)
    try:
        return frozenset(e.split("=", 1)[0] for e in detail[0]["Config"]["Env"])
    except (KeyError, IndexError, TypeError):
        return None


def _wait_healthy(runner: Runner, service: str, clock: Callable[[], float], sleep: Callable[[float], None]) -> bool:
    start = clock()
    while True:
        if health._rows(runner)[service]["health"] == "healthy":
            return True
        if clock() - start >= HEALTHY_WAIT_S:
            return False
        sleep(POLL_S)


def recover(runner: Runner, service: str, dry_run: bool, lock_path: Path, pinned_env: Mapping[str, str],
            clock: Callable[[], float], sleep: Callable[[float], None] = time.sleep) -> Outcome:
    if service not in ALLOWED:
        return Outcome(False, 0, "service_not_allowed", False)
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return Outcome(False, 0, "busy", False)
        try:
            return _recover(runner, service, dry_run, pinned_env, clock, sleep)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _recover(runner, service, dry_run, pinned_env, clock, sleep) -> Outcome:
    if not _stack(runner, "precheck", service, pinned_env, PRECHECK_TIMEOUT_S):
        return Outcome(False, 0, "precheck_refused", False)
    if dry_run:
        return Outcome(True, 0, None, False)
    started = clock()
    # shortcut: an absent container has no env to compare, so posture is unchecked then; upgrade if absent recoveries need it.
    before = _env_names(runner, service)
    if not _stack(runner, "recreate", service, pinned_env, RECREATE_TIMEOUT_S) or not _wait_healthy(runner, service, clock, sleep):
        log.warning("recovery of %s failed", service)
        return Outcome(False, int(clock() - started), "recovery_failed", True)
    after = _env_names(runner, service)
    seconds = int(clock() - started)
    if before is not None and after != before:
        log.warning("recovery of %s changed env names: missing %s, new %s", service,
                    sorted(before - (after or frozenset())), sorted((after or frozenset()) - before))
        return Outcome(False, seconds, "posture_mismatch", True)
    return Outcome(True, seconds, None, False)
