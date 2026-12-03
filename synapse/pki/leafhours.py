"""Persist SYNAPSE_PKI_LEAF_HOURS in <pki root>/leaf_hours. Stdlib only: scripts/pki.py loads this before synapse.pki.spec reads the env."""
import os
from collections.abc import MutableMapping
from pathlib import Path

ENV = "SYNAPSE_PKI_LEAF_HOURS"


def leaf_hours_path(root: Path) -> Path:
    return root / "leaf_hours"


def read_leaf_hours(root: Path) -> str | None:
    try:
        return leaf_hours_path(root).read_text().strip()
    except FileNotFoundError:
        return None


def validate_hours(raw: str) -> int:
    try:
        hours = float(raw)
    except ValueError:
        hours = float("nan")
    if not 9 <= hours <= 720:  # same bounds as spec.leaf_lifetime; False for nan
        raise ValueError(f"{ENV} must be 9 to 720, got {raw!r}")
    return int(hours)


def write_leaf_hours(root: Path, hours: int) -> None:
    validate_hours(str(hours))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(leaf_hours_path(root), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{hours}\n")
    leaf_hours_path(root).chmod(0o600)


def apply_to_env(root: Path, env: MutableMapping[str, str]) -> str:
    if env.get(ENV):
        validate_hours(env[ENV])
        return "env"
    raw = read_leaf_hours(root)
    if not raw:
        return "default"
    try:
        validate_hours(raw)
    except ValueError as e:
        raise ValueError(f"{e} (from {leaf_hours_path(root)})") from None
    env[ENV] = raw
    return "file"


def record_env(root: Path, env: MutableMapping[str, str]) -> None:
    """Keep a lifetime that so far lives only in the environment, so a restarted renewer reads it back. Never replaces a recorded one."""
    if env.get(ENV) and not read_leaf_hours(root):
        hours = validate_hours(env[ENV])
        write_leaf_hours(root, hours)
        print(f"leaf hours {hours} recorded in {leaf_hours_path(root)}", flush=True)
