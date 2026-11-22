import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TextIO

from synapse.setup.paths import Paths


@dataclass(frozen=True)
class RunResult:
    rc: int
    stdout: str


Runner = Callable[..., RunResult]


def real_runner(argv: Sequence[str], *, env: Mapping[str, str] | None = None, tty: bool = False) -> RunResult:
    if tty:
        return RunResult(subprocess.run(list(argv), env=env, timeout=None).returncode, "")  # interactive: no timeout, the user sets the pace
    p = subprocess.run(list(argv), env=env, capture_output=True, text=True, timeout=120)
    return RunResult(p.returncode, p.stdout + p.stderr)


@dataclass
class Ctx:
    paths: Paths
    run: Runner
    now: Callable[[], datetime]
    out: TextIO
    err: TextIO
    tty: bool
    platform: str = sys.platform


def podman_ok(ctx: Ctx) -> bool:
    try:
        return ctx.run(["podman", "volume", "ls"]).rc == 0
    except (OSError, subprocess.SubprocessError):  # podman is not installed, or it hung
        return False
