"""What the providers should hold, read from the store: approved uploads are documents to put, withdrawn ones to delete.

The folders are the truth (level-triggered sync): nothing here remembers an event, so a crash between a local commit and any record of it
loses nothing. Drafts are never wanted. The bank's own documents are wanted only for the one-shot bulk ingest (include_bank)."""
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path

from synapse.knowledge import passages
from synapse.knowledge.docstore import SIDECAR, STEM, DocStore
from synapse.knowledge.ground.ingest_wire import Doc, WireError, body_of
from synapse.knowledge.ground.mapping import doc_labels

log = logging.getLogger("synapse.knowledge.sync")


@dataclass(frozen=True)
class Want:
    id: str
    op: str   # "put": an approved document; "delete": a withdrawn one
    doc: Doc | None = None
    superseded_by: str | None = None   # a deleted id: the edition whose PUT withdraws it in the same swap
    scope: str = passages.SHARED
    tags: tuple[str, ...] = ()

    @property
    def fingerprint(self) -> str:
        """What a sync record must match to be current: the record hash of a put, nothing for a delete."""
        return self.doc.record_sha256 if self.doc else ""


def _doc(path: Path, supersedes: tuple[str, ...], approved: bool) -> Want:
    meta, _title, _sections = passages.parse(path)
    tags = tuple(sorted(set(meta.get("tags", "").replace(",", " ").split())))
    scope = meta.get("scope", passages.SHARED)
    doc = Doc(path.stem, body_of(path.read_text(encoding="utf-8")), doc_labels(meta["audience"], scope), meta["effective_date"], tags,
              meta["approved_by"] if approved else "", supersedes=supersedes)
    return Want(path.stem, "put", doc, scope=scope, tags=tags)


def _sidecar_editions(store: DocStore) -> dict[str, str]:
    """withdrawn id -> the edition that replaced it, from the sidecars. An edition's PUT must carry the same supersedes every time it is
    rebuilt, or its record hash changes and the provider answers revision_conflict for good."""
    out = {}
    for p in store.withdrawn.glob(f"*{SIDECAR}") if store.withdrawn.is_dir() else []:
        doc_id = p.name.removesuffix(SIDECAR)
        new = store.withdrawal(doc_id)["superseded_by"]
        if new and re.fullmatch(STEM, doc_id) and (store.withdrawn / f"{doc_id}.md").is_file():
            out[doc_id] = new
    return out


def desired_state(store: DocStore, *, include_bank: bool = False) -> dict[str, Want]:
    """The one edition rule: a document whose front matter says `superseded_by: X`, with X a wanted document, is replaced by X. X's PUT lists every
    replaced id in supersedes (those named by front matter and by a withdrawal sidecar), and the provider withdraws them in the same swap. The old id
    is never a put: it is a delete that waits for X. An X that is not there leaves the old document a plain put (nothing to supersede it)."""
    editions = _sidecar_editions(store)
    wants: dict[str, Want] = {}
    named: dict[str, str] = {}
    roots = [store.approved, *([store.bank] if include_bank else [])]
    for root in roots:
        for p in passages.document_paths(root) if root.is_dir() else []:
            try:
                wants[p.stem] = _doc(p, (), approved=True)
                named[p.stem] = passages.parse(p)[0].get("superseded_by", "")
            except (ValueError, OSError, UnicodeDecodeError, WireError):
                log.error("sync skips an unreadable approved document id=%s", p.stem)   # never listed, never deleted from a provider
    for old, new in named.items():
        if new != old and new in wants:
            editions[old] = new
    for old in named:
        if (new := editions.get(old)) and new != old and new in wants:
            w = wants[old]
            wants[old] = Want(old, "delete", superseded_by=new, scope=w.scope, tags=w.tags)
    for id, w in list(wants.items()):
        if w.op == "put" and (supersedes := tuple(sorted(old for old, new in editions.items() if new == id))):
            wants[id] = replace(w, doc=replace(w.doc, supersedes=supersedes))
    for p in passages.document_paths(store.withdrawn) if store.withdrawn.is_dir() else []:
        try:
            meta = passages.parse(p)[0]
            scope, tags = meta.get("scope", passages.SHARED), tuple(sorted(set(meta.get("tags", "").replace(",", " ").split())))
        except (ValueError, OSError, UnicodeDecodeError):
            scope, tags = passages.SHARED, ()   # still withdrawn: the default route's providers hear it
        wants[p.stem] = Want(p.stem, "delete", superseded_by=editions.get(p.stem), scope=scope, tags=tags)
    return wants


def draft_want(store: DocStore, doc_id: str) -> Want:
    """A draft as it would be sent, for the dry run at upload. No approver yet: the field is left out of the record."""
    return _doc(store.drafts / f"{doc_id}.md", (), approved=False)

