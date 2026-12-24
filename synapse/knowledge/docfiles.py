"""File helpers of the document store: durable writes, the folder sync, and the metadata a listing shows (split from docstore.py)."""
import logging
import os
from pathlib import Path

from synapse.guard import mask_display
from synapse.knowledge import passages
from synapse.knowledge.ground.ingest_wire import body_of, text_sha256

PREVIEW = 600
STEM = r"[a-z][a-z0-9-]{0,40}"   # a document id
SIDECAR = ".withdrawn.json"   # beside a withdrawn file: who, when, and the edition that replaced it
log = logging.getLogger("synapse.knowledge")


def write_synced(path: Path, text: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def sync_dirs(*dirs: Path) -> None:
    """A rename is durable only once its folder is synced."""
    for d in dirs:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def drop_sidecar(side: Path, doc_id: str) -> None:
    """Rollback cleanup that never raises: a sidecar left beside an approved file is ignored, and recover() drops it at startup."""
    try:
        side.unlink(missing_ok=True)
    except OSError:
        log.error("document withdraw sidecar left id=%s", doc_id)


def tags(meta: dict) -> list[str]:
    return sorted(set(meta.get("tags", "").replace(",", " ").split()))


def preview(body: str) -> str:
    """Mask, then cut: a cut first could leave "2025" of a card as a plain year. Only a window 4x the preview is masked, so the cost
    is bounded; a number straddling the window edge starts past the cut, and a run reaching from before the cut to past the edge
    still holds 4+ digits inside the window, so it is withheld. A placeholder the cut splits ("[numb") is dropped whole.
    """
    text = mask_display(body.strip()[:PREVIEW * 4], years=True)[:PREVIEW]
    return text[:text.rfind("[")] if text.rfind("[") > text.rfind("]") else text


def file_meta(path: Path) -> dict:
    meta, title, sections = passages.parse(path)
    body = body_of(path.read_text(encoding="utf-8"))
    return {"id": path.stem, "title": mask_display(title, years=True), "audience": meta["audience"], "effective_date": meta["effective_date"], "tags": tags(meta),
            "approved_by": meta["approved_by"], "chars": len(body), "sha256": text_sha256(body),
            "sections": len(sections), "preview": preview(body)}
