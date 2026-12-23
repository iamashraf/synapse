"""What the providers should hold, read from the store: approved uploads are documents to put, withdrawn ones to delete.

The folders are the truth (level-triggered sync): nothing here remembers an event, so a crash between a local commit and any record of it
loses nothing. Drafts are never wanted. The bank's own documents are wanted only for the one-shot bulk ingest (include_bank)."""
import logging
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from synapse.knowledge import passages
from synapse.knowledge.docstore import SIDECAR, STEM, DocStore
from synapse.knowledge.ground.ingest_wire import Doc, WireError, body_of
from synapse.knowledge.ground.mapping import doc_labels

log = logging.getLogger("synapse.knowledge.sync")
_logged: dict[Path, set[tuple[str, str]]] = {}   # per store: the refused links already logged, so a tick or a status call does not repeat them


@dataclass(frozen=True)
class Want:
    id: str
    op: str   # "put": an approved document; "delete": a withdrawn one
    doc: Doc | None = None
    superseded_by: str | None = None   # a deleted id: the edition whose PUT withdraws it in the same swap
    scope: str = passages.SHARED
    tags: tuple[str, ...] = ()
    front: tuple[str, ...] = ()   # the ids in doc.supersedes that a front-matter link named (a person has not approved them in the console)
    by_link: bool = False   # a delete whose only cause is a front-matter link: a supersede delete, sent only when the new edition is confirmed and a person has allowed it
    labels: tuple[str, ...] = ()   # a delete: the labels the document was readable under, for the retain check that a new edition does not narrow them (E18)
    row_key: str = ""   # set by plan() on a put whose supersedes it cut for one provider: the unfiltered record hash, so the outbox row and the console see one want

    @property
    def fingerprint(self) -> str:
        """What a sync record must match to be current: the record hash of a put, nothing for a delete."""
        return self.row_key or (self.doc.record_sha256 if self.doc else "")


def _doc(path: Path, supersedes: tuple[str, ...], approved: bool, meta: dict | None = None) -> Want:
    meta = meta or passages.parse(path)[0]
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


def _links(wants: dict[str, Want], named: dict[str, str], root_of: dict[str, str], problems: dict[str, str]) -> dict[str, str]:
    """old id -> its final edition, from the front-matter links. A link is honoured only when its target is a readable document in the same folder
    and has a later effective_date; every link is followed to the end of its chain. A cycle, or a link that fails a test, is a problem (a fixed
    code, logged at error): the document is left a plain put and nothing is withdrawn on its account."""
    cand = {old: new for old, new in named.items() if new in wants}
    for old in cand:
        seen, cur = {old}, old
        while cur in cand and cand[cur] not in seen:
            cur = cand[cur]
            seen.add(cur)
        if cur in cand:   # the next link goes back into the walk
            problems[old] = "edition_cycle"
    ok: dict[str, str] = {}
    for old, new in cand.items():
        if old in problems:
            continue
        if root_of[old] != root_of[new]:
            problems[old] = "edition_cross_root"   # the bank script and the service must compute the same record for the new edition
        elif not _later(wants[new].doc.effective_date, wants[old].doc.effective_date):
            problems[old] = "edition_not_newer"
        else:
            ok[old] = new
    final = {}
    for old in ok:
        cur = old
        while cur in ok:
            cur = ok[cur]
        final[old] = cur
    return final


def _later(new: str, old: str) -> bool:
    try:
        return date.fromisoformat(new) > date.fromisoformat(old)
    except ValueError:
        return False


def desired_editions(store: DocStore, *, include_bank: bool = False) -> tuple[dict[str, Want], dict[str, str]]:
    """The wanted documents and the edition problems (id -> fixed code).

    The one edition rule: a document whose front matter says `superseded_by: X` is replaced by X's final edition, if the link passes _links. That
    edition's PUT lists every replaced id in supersedes (front matter, and the withdrawal sidecar of a console edition), and the provider withdraws
    them in the same swap. The old id is never a put: it is a delete that waits for the edition. Want.front names the ids that came from
    front matter: the sender withdraws those only after a person has allowed it (engine.ALLOW_SUPERSEDE)."""
    editions = _sidecar_editions(store)
    wants: dict[str, Want] = {}
    named: dict[str, str] = {}
    root_of: dict[str, str] = {}
    roots = [("approved", store.approved), *([("bank", store.bank)] if include_bank else [])]
    for name, root in roots:
        for p in passages.document_paths(root) if root.is_dir() else []:
            try:
                meta = passages.parse(p)[0]
                wants[p.stem] = _doc(p, (), approved=True, meta=meta)
                named[p.stem], root_of[p.stem] = meta.get("superseded_by", ""), name
            except (ValueError, OSError, UnicodeDecodeError, WireError):
                log.error("sync skips an unreadable approved document id=%s", p.stem)   # never listed, never deleted from a provider
    problems: dict[str, str] = {}
    final = _links(wants, {o: n for o, n in named.items() if n}, root_of, problems)
    seen = _logged.setdefault(store.approved, set())
    seen &= set(problems.items())   # a link fixed and broken again is logged again
    for id, code in sorted(problems.items() - seen):
        log.error("sync edition link refused id=%s code=%s: both documents stay as they are", id, code)
        seen.add((id, code))
    for old, new in final.items():
        w = wants[old]
        wants[old] = Want(old, "delete", superseded_by=new, scope=w.scope, tags=w.tags, by_link=True, labels=w.doc.labels)
    for id, w in list(wants.items()):
        front = tuple(sorted(old for old, new in final.items() if new == id))
        if w.op == "put" and (supersedes := tuple(sorted({*front, *(old for old, new in editions.items() if new == id)}))):
            wants[id] = replace(w, doc=replace(w.doc, supersedes=supersedes), front=front)
    for p in passages.document_paths(store.withdrawn) if store.withdrawn.is_dir() else []:
        try:
            meta = passages.parse(p)[0]
            scope, tags = meta.get("scope", passages.SHARED), tuple(sorted(set(meta.get("tags", "").replace(",", " ").split())))
            labels = doc_labels(meta["audience"], scope)
        except (ValueError, OSError, UnicodeDecodeError):
            scope, tags, labels = passages.SHARED, (), ()   # still withdrawn: the default route's providers hear it
        wants[p.stem] = Want(p.stem, "delete", superseded_by=editions.get(p.stem), scope=scope, tags=tags, labels=labels)
    return wants, problems


def desired_state(store: DocStore, *, include_bank: bool = False) -> dict[str, Want]:
    return desired_editions(store, include_bank=include_bank)[0]


def draft_want(store: DocStore, doc_id: str) -> Want:
    """A draft as it would be sent, for the dry run at upload. No approver yet: the field is left out of the record."""
    return _doc(store.drafts / f"{doc_id}.md", (), approved=False)

