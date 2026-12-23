"""The host's own copies of a purged document: the file, and the answers that quote it.

The file is hollowed, never deleted. The withdrawn file is what keeps the id out of every search (engine.withdrawn), keeps the name taken (docstore) and routes the
withdraw to the providers (scope and tags come from its front matter). Hollowing keeps the front matter and replaces the title and the text with a fixed line,
so nothing that was written in the document survives, and every reader of the folder still parses it."""
import json
import logging
import os
import tempfile
from pathlib import Path

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.docstore import DocStore, _sync_dirs
from synapse.knowledge.ground.ingest_wire import body_of

log = logging.getLogger("synapse.knowledge")
HOLLOW = "# Purged\n"
REMOVED = "[removed: the source was purged]"


def hollow(store: DocStore, doc_id: str) -> None:
    """Replace the withdrawn file's text with HOLLOW, durably and atomically. The same call again changes nothing."""
    path = store.withdrawn / f"{doc_id}.md"
    text = path.read_text(encoding="utf-8")
    if body_of(text) == HOLLOW:
        return
    front = text.split("---\n", 2)[1]
    fd, tmp = tempfile.mkstemp(dir=store.withdrawn, prefix=".purge-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"---\n{front}---\n{HOLLOW}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    _sync_dirs(store.withdrawn)


def _citing(answers: AnswerLog, doc_id: str) -> list[str]:
    """The ids of the logged answers that cite a passage of the document."""
    with answers._db() as db:
        rows = db.execute("SELECT answer_id, body FROM answers WHERE body LIKE ?", (f"%{doc_id}%",)).fetchall()
    out = []
    for r in rows:
        body = json.loads(r["body"])
        if any(p.get("document") == doc_id and p.get("passage_id") in body.get("cited", []) for p in body.get("passages", [])):
            out.append(r["answer_id"])
    return out


def count_answers(answers: AnswerLog | None, doc_id: str) -> int:
    return len(_citing(answers, doc_id)) if answers else 0


def scrub_answers(answers: AnswerLog | None, doc_id: str) -> int:
    """For an erasure: the spoken text of every answer that cited the document, which may repeat it, becomes REMOVED. The citation row (id, edition, dates) stays.
    The log's connections zero freed pages (secure_delete), so the text leaves the file. Returns how many answers changed."""
    if answers is None:
        return 0
    ids = _citing(answers, doc_id)
    with answers._db() as db:
        for answer_id in ids:
            row = db.execute("SELECT body FROM answers WHERE answer_id=?", (answer_id,)).fetchone()
            body = json.loads(row["body"])
            body["spoken"] = REMOVED
            db.execute("UPDATE answers SET body=? WHERE answer_id=?", (json.dumps(body), answer_id))
    if ids:
        log.info("document purge scrubbed answers count=%d", len(ids))
    return len(ids)
