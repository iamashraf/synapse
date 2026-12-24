"""The host's own copies of a purged document: the file, and the answers that quote it.

The file is hollowed, never deleted. The withdrawn file is what keeps the name taken (docstore) and routes the withdraw to the providers (scope and tags come from
its front matter). The ledger keeps the id out of every search (engine.withdrawn). Hollowing keeps the front matter and replaces the title and the text with a
fixed line, so nothing that was written in the document survives, and every reader of the folder still parses it. Every call here can be repeated."""
import logging
import os
import tempfile
from pathlib import Path

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.docfiles import sync_dirs
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_wire import body_of
from synapse.knowledge.passages import parse

log = logging.getLogger("synapse.knowledge")
HOLLOW = "# Purged\n"
REMOVED = "[removed: the source was purged]"


def _rewrite(path: Path, front: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".purge-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"---\n{front}---\n{HOLLOW}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    sync_dirs(path.parent)


def hollow(store: DocStore, doc_id: str) -> None:
    """Replace the withdrawn file's text with HOLLOW, durably and atomically, and drop the text from the approved-text cache. The same call again changes
    nothing. A file that is gone has no text left to hollow, and the ledger keeps the name taken."""
    path = store.withdrawn / f"{doc_id}.md"
    try:
        text = path.read_text(encoding="utf-8")
        if body_of(text) != HOLLOW:
            _rewrite(path, text.split("---\n", 2)[1])
    except FileNotFoundError:
        pass
    for forget in store.purge_hooks:
        forget(doc_id)


def title_of(store: DocStore, doc_id: str) -> str | None:
    """The title the withdrawn file still has: an answer logged before doc_id was kept names its document by it. None once the file is hollow or gone."""
    path = store.withdrawn / f"{doc_id}.md"
    try:
        return None if body_of(path.read_text(encoding="utf-8")) == HOLLOW else parse(path)[1]
    except (FileNotFoundError, ValueError):
        return None


def count_answers(answers: AnswerLog | None, doc_id: str, title: str | None = None) -> int:
    return len(answers.citing(doc_id, title)) if answers else 0


def scrub_answers(answers: AnswerLog | None, doc_id: str, title: str | None = None) -> int:
    """For an erasure: the spoken text, the stored title and the review notes of every answer that showed the document become REMOVED or its id. The log's
    connections zero freed pages (secure_delete) and the WAL is truncated, so the text leaves the files. Returns how many answers changed."""
    if answers is None:
        return 0
    n = answers.scrub_spoken(doc_id, REMOVED, title)
    if n:
        log.info("document purge scrubbed answers count=%d", n)
    return n
