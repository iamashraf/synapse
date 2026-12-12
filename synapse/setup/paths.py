import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    root: Path
    env_file: Path
    pki_dir: Path
    secrets_dir: Path
    out_dir: Path
    roster: Path
    ant_dir: Path
    watcher_pidfile: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Paths":
        env = os.environ if env is None else env
        root = Path(env.get("SYNAPSE_ROOT") or Path(__file__).resolve().parents[2]).resolve()
        out = root / "results/stack"
        return cls(
            root=root,
            env_file=root / ".env",
            pki_dir=Path(env.get("SYNAPSE_PKI_DIR") or root / ".pki"),
            secrets_dir=root / ".secrets",
            out_dir=out,
            roster=root / ".secrets/demo/demo-roster.md",
            ant_dir=Path(env.get("SYNAPSE_ANT_DIR") or Path.home() / ".config/anthropic"),
            watcher_pidfile=out / "pki-watch.pid",
        )


def env_values(path: Path) -> dict[str, str]:
    """KEY=value pairs of a .env file; empty when it cannot be read."""
    out = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip().strip("'\"")
    return out


def stack_argv(paths: Paths, *args: str) -> list[str]:
    return ["sh", str(paths.root / "scripts/stack.sh"), *args]


def pki_argv(paths: Paths, *args: str) -> list[str]:
    return [str(paths.root / ".venv/bin/python"), str(paths.root / "scripts/pki.py"), *args]


def pki_env(paths: Paths, leaf_hours: int | None = None) -> dict[str, str]:
    """Environment for pki.py; an explicit --leaf-hours beats an exported SYNAPSE_PKI_LEAF_HOURS so the output never lies."""
    env = {**os.environ, "SYNAPSE_PKI_DIR": str(paths.pki_dir)}
    if leaf_hours is not None:
        env["SYNAPSE_PKI_LEAF_HOURS"] = str(leaf_hours)
    return env
