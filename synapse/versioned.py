"""Helpers shared by the prompt registry and the flow registry: atomic writes, duplicate-key refusal, UTC stamps,
and the transition record."""
import contextlib
import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

STATES = ("candidate", "active", "retired", "rejected")
VERSION = re.compile(r"v[0-9]{3}")


def utcnow() -> datetime:
    return datetime.now(UTC)


def write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY)  # the rename itself survives a power cut only once the directory is synced
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def stamp(now: Callable[[], datetime]) -> str:
    return now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_z(t: float | None) -> str | None:
    """An epoch time as stamp() writes it; None stays None."""
    return None if t is None else stamp(lambda: datetime.fromtimestamp(t, UTC))


def no_duplicate_keys(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ValueError(f"duplicate key {dupes}")
    return dict(pairs)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Transition(_Strict):
    version: str
    from_state: str | None
    to_state: str
    at: str
    reason: str
