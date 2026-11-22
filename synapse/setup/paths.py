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
            roster=root / "secrets/demo-roster.md",
            ant_dir=Path(env.get("SYNAPSE_ANT_DIR") or Path.home() / ".config/anthropic"),
            watcher_pidfile=out / "pki-watch.pid",
        )
