"""Start-up recovery of the document store (split from docstore.py)."""
import logging
import os
import re
from typing import TYPE_CHECKING

from synapse.knowledge.docfiles import SIDECAR, STEM, sync_dirs

if TYPE_CHECKING:
    from synapse.knowledge.docstore import DocStore

log = logging.getLogger("synapse.knowledge")


def recover(store: DocStore) -> None:
    """At startup, before any document request: a sidecar without its moved file is a withdraw that never reached the move
    (or was rolled back); drop it. If it names an edition that is already approved, the edition's commit happened: finish the move."""
    with store.lock:
        for p in store.withdrawn.glob(f"*{SIDECAR}") if store.withdrawn.is_dir() else []:
            doc_id = p.name.removesuffix(SIDECAR)
            new = store.withdrawal(doc_id)["superseded_by"]
            edition_live = bool(new) and (store.approved / f"{new}.md").is_file()
            if (store.withdrawn / f"{doc_id}.md").is_file():
                if edition_live:   # a crash after both moves, before the draft's unlink: the edition must not also read as a draft
                    (store.drafts / f"{new}.md").unlink(missing_ok=True)
                continue
            if edition_live and re.fullmatch(STEM, doc_id) and (store.approved / f"{doc_id}.md").is_file():
                os.replace(store.approved / f"{doc_id}.md", store.withdrawn / f"{doc_id}.md")
                (store.drafts / f"{new}.md").unlink(missing_ok=True)   # the edition's draft, left by the crash
                sync_dirs(store.withdrawn, store.approved)
                log.warning("document edition finished at startup id=%s supersedes=%s", new, doc_id)
            else:
                p.unlink(missing_ok=True)
        for p in store.withdrawn.glob(".*.withdrawn.tmp") if store.withdrawn.is_dir() else []:
            p.unlink(missing_ok=True)
