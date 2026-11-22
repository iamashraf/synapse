import io
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from synapse.setup.ctx import Ctx, RunResult
from synapse.setup.paths import Paths
from synapse.setup.registry import ENV_KEYS, REGISTRY

SENTINEL = "SENTINEL"


class FakeRunner:
    """Records argv lists. `answers` is a callable(argv) or a dict keyed by a prefix of the joined argv."""

    def __init__(self, answers: Callable | Mapping[str, RunResult] | None = None):
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, env=None, tty=False) -> RunResult:
        argv = list(argv)
        self.calls.append(argv)
        if callable(self.answers):
            return self.answers(argv)
        joined = " ".join(argv)
        for key, res in (self.answers or {}).items():
            if joined.startswith(key):
                return res
        return RunResult(0, "")


def make_ctx(tmp_path: Path, run=None, now=None, platform=None) -> tuple[Ctx, Paths]:
    paths = Paths.from_env({"SYNAPSE_ROOT": str(tmp_path), "SYNAPSE_ANT_DIR": str(tmp_path / "ant")})
    ctx = Ctx(
        paths=paths,
        run=run or FakeRunner(),
        now=now or (lambda: datetime(2026, 11, 22, tzinfo=timezone.utc)),
        out=io.StringIO(),
        err=io.StringIO(),
        tty=False,
        platform=platform or sys.platform,
    )
    return ctx, paths


def seed_secrets(paths: Paths) -> set[str]:
    """Write every file, audit and env secret with a unique sentinel value (mode 600). Returns the values."""
    values: set[str] = set()

    def val(tag: str) -> str:
        v = f"{SENTINEL}-{len(values):03d}-{tag}"
        values.add(v)
        return v

    def write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)  # mkdir mode only reaches the leaf and is masked by umask; doctor asserts dir modes
        path.write_text(text)
        path.chmod(0o600)

    for c in REGISTRY:
        if c.kind == "file":
            write(paths.root / c.location, val(c.name) + "\n")
        elif c.kind == "audit":
            write(paths.root / c.location / "audit-key-1.key", val(c.name) + "\n")
    lines = [f"{k}={val(k)}" for k in (*ENV_KEYS, "TEST_RESET_TOKEN")]
    write(paths.env_file, "\n".join(lines) + "\n")
    return values


def assert_no_leak(text: str, values: set[str]) -> None:
    leaked = [v for v in values if v in text]
    assert not leaked, f"{len(leaked)} secret value(s) leaked"
