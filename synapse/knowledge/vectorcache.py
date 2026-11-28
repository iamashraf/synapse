"""Passage vectors kept between index builds, keyed by the SHA-256 of the embedded text (ADR 0150).

A document change then embeds only the passages whose text is new; the rest come from the cache. After each build (and after a
withdraw's drop) the cache is replaced by exactly the live index's passages, so a withdrawn document's vectors leave with it.
The optional file, under the knowledge data folder, holds the model id, the hashes and the vectors: never any text. It is best
effort: an unreadable or foreign file means a full embed, and a failed write removes the old file rather than fail the change.
"""
import hashlib
import logging
import os
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

log = logging.getLogger("synapse.knowledge")
MAX_ROWS = 50_000   # 77 MB of vectors at 384 wide: a larger file is a miss (a full embed), never a large allocation
MEMBERS = {"model.npy", "keys.npy", "vectors.npy"}


def _member(zf: zipfile.ZipFile, name: str) -> tuple[tuple[int, ...], np.dtype]:
    """Shape and dtype from one .npy member's header alone; its declared size must be exactly header plus data."""
    info = zf.getinfo(name)
    with zf.open(info) as f:
        version = np.lib.format.read_magic(f)
        shape, fortran, dtype = (np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0)(f)
        if fortran or dtype.hasobject or info.file_size != f.tell() + int(np.prod(shape, dtype=np.int64)) * dtype.itemsize:
            raise ValueError("member")
    return shape, dtype


class VectorCache:
    def __init__(self, path: Path | None = None, model_id: str | None = None, dim: int | None = None):
        """`dim` is the embedder's vector width. Without a path, a model id and a width the cache lives in memory only."""
        self._path = Path(path) if path is not None and model_id and dim else None
        self._model, self._dim = model_id, dim
        self._lock = threading.Lock()
        self._vectors: dict[str, np.ndarray] = self._read()

    @staticmethod
    def key(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def vectors(self, texts: list[str], embed: Callable[[list[str]], np.ndarray]) -> np.ndarray:
        """One row per text: from the cache, or embedded now (only the missing ones, each once). The cache is not changed here."""
        keys = [self.key(t) for t in texts]
        with self._lock:
            known = dict(self._vectors)
        missing = {k: t for k, t in zip(keys, texts) if k not in known}
        new = embed(list(missing.values()))
        known.update(zip(missing, np.asarray(new, dtype=np.float32)))
        return np.vstack([known[k] for k in keys]) if keys else np.asarray(new, dtype=np.float32)

    def keep(self, texts: list[str], vectors: np.ndarray) -> None:
        """The live index's passages: everything else is dropped, in memory and in the file."""
        with self._lock:
            self._vectors = {self.key(t): np.asarray(v, dtype=np.float32) for t, v in zip(texts, vectors)}
            self._write()

    def _read(self) -> dict[str, np.ndarray]:
        if self._path is None or not self._path.exists():
            return {}
        try:
            if self._path.stat().st_size > MAX_ROWS * (self._dim * 4 + 256) + 65536:
                raise ValueError("size")
            with zipfile.ZipFile(self._path) as zf:   # every check reads headers only: nothing is decompressed past them
                if set(zf.namelist()) != MEMBERS or len(zf.namelist()) != len(MEMBERS):
                    raise ValueError("members")
                (vshape, vtype), (kshape, ktype), (mshape, mtype) = (_member(zf, f"{n}.npy") for n in ("vectors", "keys", "model"))
                if (vtype != np.dtype("<f4") or len(vshape) != 2 or vshape[1] != self._dim or not vshape[0] <= MAX_ROWS
                        or ktype != np.dtype("<U64") or kshape != vshape[:1] or mtype.kind != "U" or mtype.itemsize > 1024 or mshape != ()):
                    raise ValueError("shape")
            with np.load(self._path, allow_pickle=False) as z:
                model, keys, vectors = str(z["model"]), z["keys"], z["vectors"]
            if (model != self._model or keys.ndim != 1 or vectors.ndim != 2 or len(keys) != len(vectors) or vectors.dtype != np.float32
                    or vectors.shape[1] != self._dim):
                raise ValueError("shape")
            return {str(k): v for k, v in zip(keys, vectors)}
        except Exception:   # best effort: a full embed instead (fixed text, the file is never echoed)
            log.warning("passage vector cache unreadable: embedding every passage")
            return {}

    def _write(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                rows = list(self._vectors.values())
                np.savez(f, model=np.array(self._model), keys=np.array(list(self._vectors), dtype="U64"),
                         vectors=np.vstack(rows) if rows else np.empty((0, 0), np.float32))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except Exception:
            log.warning("passage vector cache not saved: the next start embeds every passage")
            for p in (tmp, self._path):   # an old file would still hold a withdrawn document's vectors
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    log.error("passage vector cache file left in place")
