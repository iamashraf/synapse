"""The reconciler's diff: what a provider holds against what it should hold. Pure, so every drift case is a table row.

Never resurrects: a provider tombstone under an id Synapse wants is a conflict for a person, never a retry. Never deletes what Synapse
does not know: an id the provider holds that is in no folder is counted, not touched."""
import logging
from dataclasses import dataclass, field, replace
from itertools import combinations

from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.sync.desired import Want


@dataclass(frozen=True)
class Action:
    id: str
    op: str   # "put", "delete" or "unroute" (a delete that keeps no tombstone: the id may come back)
    revision: int | None   # a put over a live record that differs: one more than the provider's, so it is neither stale nor a conflict
    reason: str   # missing, drifted, failed, not_withdrawn, unrouted
    plain: bool = False   # a retain edition's first step: sent without its supersedes, so a refused history (labels, E18) never blocks the edition itself


log = logging.getLogger("synapse.knowledge.sync")
LIVE = ("indexed", "pending", "failed")   # a record the provider has not withdrawn: a retained edition is one of these with a successor, and a route change never erases it
HELD = ("indexed", "pending", "withdrawn")   # an id in one of these states is held, or tombstoned by an earlier send: the only ones a supersedes may name


@dataclass
class Plan:
    wants: dict[str, Want] = field(default_factory=dict)   # the wants as this provider is sent them: supersedes cut to the ids it holds (use these, not the caller's)
    dropped: dict[str, tuple[str, ...]] = field(default_factory=dict)   # edition id -> the replaced ids this provider never held, left out of its PUT
    actions: list[Action] = field(default_factory=list)
    synced: dict[str, RemoteDoc] = field(default_factory=dict)   # id -> what the provider holds, for each document already in step
    conflicts: dict[str, str] = field(default_factory=dict)   # id -> fixed code: a person decides
    waiting: set[str] = field(default_factory=set)   # pending at the provider, or an old edition waiting for its edition
    keeping: set[str] = field(default_factory=set)   # editions decided as keep: their replaced editions are never withdrawn
    downgraded: set[str] = field(default_factory=set)   # keep editions whose provider stopped retaining before step two: sent plain, a conflict for a person
    held_back: dict[str, str] = field(default_factory=dict)   # replaced editions that must not be deleted (narrowed readers E18, a provider that stopped retaining): id -> the conflict code a person sees
    decided: dict[str, bool] = field(default_factory=dict)   # edition id -> keep (True) or erase, decided now for the first time: the caller stores it (E20)
    predecessor: set[str] = field(default_factory=set)   # a retain edition whose replaced editions are not indexed yet (v0.4 E4)
    not_held: set[str] = field(default_factory=set)   # a front-matter link's old id this provider does not hold: nothing to withdraw, and its status says so
    unknown: int = 0


MAX_SUBSET = 10   # a supersedes list is read back from a record's hash by trying its subsets: 2**10 hashes at most


def _in_step(want: Want, held: RemoteDoc) -> bool:
    """A provider that omits the record hash confirms nothing for a retain edition (its history is a part of that hash)."""
    return held.content_sha256 == want.doc.content_sha256 and (held.record_sha256 == want.doc.record_sha256 or (held.record_sha256 is None and not want.doc.keep_superseded))


def _confirmed(edition: Want, remote: dict[str, RemoteDoc]) -> bool:
    """The provider holds the edition in step, and says so by its record hash (a provider that omits the hash confirms nothing)."""
    got = remote.get(edition.id)
    return bool(got and edition.doc and got.record_sha256 == edition.doc.record_sha256 and _in_step(edition, got))


def _tombstoned(want: Want, held: RemoteDoc | None) -> bool:
    return bool(held and want.doc.supersedes and held.record_sha256 == want.doc.record_sha256)


def _kept_list(want: Want, held: RemoteDoc | None) -> tuple[str, ...] | None:
    """The supersedes list a retained record was sent with, read back from its record hash: the fallback when no list is stored (an outbox that predates it or was reset)."""
    ids = want.doc.supersedes
    if not (held and held.record_sha256 and ids and len(ids) <= MAX_SUBSET):
        return None
    for n in range(len(ids), 0, -1):
        for sub in combinations(ids, n):
            if replace(want.doc, supersedes=sub, keep_superseded=True).record_sha256 == held.record_sha256:
                return sub
    return None


def _decide(want: Want, held: RemoteDoc | None, retain: bool, remote: dict[str, RemoteDoc]) -> bool:
    """Keep or erase, for an edition no one has decided for yet (E20: decided once, then stored; a capabilities change never changes it). A record the provider
    already holds shows what it was sent as: tombstoning, or keeping (it is sent in full, or an old edition is linked to it). One that matches neither of
    today's forms was sent before retain existed, so it stays a tombstoning edition."""
    if _tombstoned(want, held):
        return False
    if any((old := remote.get(i)) and old.state in LIVE and old.superseded_by == want.id for i in want.doc.supersedes) or (held and held.record_sha256 == replace(want.doc, keep_superseded=True).record_sha256):
        return True
    if held and held.record_sha256 not in (None, replace(want.doc, supersedes=(), keep_superseded=False).record_sha256):
        return False
    return retain


def _narrowed(edition: Want, wants: dict[str, Want], skip: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The replaced editions whose readers the new edition has fewer of (E18: its labels must be a subset of theirs, or the provider answers 422 for good).
    Not retained: a caller who could read the old text but not the new would still be given it. The old edition is left exactly as the provider holds it
    and a person is told (a conflict): withdrawing it would be a tombstone, which cannot be undone."""
    bad = tuple(i for i in edition.doc.supersedes if i not in skip and (old := wants.get(i)) and old.labels and not set(edition.doc.labels) <= set(old.labels))
    for i in bad:
        log.error("document.sync id=%s code=retain_labels_narrowed old=%s: not retained, the old edition is kept as it is for a person to decide", edition.id, i)
    return bad


def _for_provider(wants: dict[str, Want], routed: set[str], remote: dict[str, RemoteDoc], retain: bool, modes: dict[str, bool], sent_before: dict[str, tuple[str, ...]], out: Plan) -> None:
    """A PUT withdraws what its supersedes names, so a provider is sent only the ids it holds or has tombstoned: for an id it never held it would
    create a tombstone. Only front-matter ids are cut: a console withdrawal was approved by a person and is tombstoned anyway, so it stays in the one swap.
    An edition decided as keep (contract v0.4) is cut on every id the provider does not hold, since it refuses an unknown target (E4), is sent keep_superseded,
    and is never sent a shorter list than the provider already holds (E7): the list it was last sent is stored (sent_before). The record hash is of what is sent, so the in-step test compares this provider's
    record with its own."""
    out.wants = dict(wants)
    for id, w in wants.items():
        if w.op != "put" or not w.doc.supersedes:
            continue
        held = remote.get(id)
        keep = modes.get(id)
        if keep is None:
            keep = _decide(w, held, retain, remote)
            if id in routed:
                out.decided[id] = keep
        if not keep:
            cut = tuple(i for i in w.front if i not in remote or remote[i].state not in HELD)
            sent, narrow = tuple(i for i in w.doc.supersedes if i not in cut), ()
        else:
            prev = sent_before.get(id) or _kept_list(w, held) or ()
            if not retain and not prev:   # the provider stopped retaining before step two: nothing is sent that would tombstone, and a person is told
                out.wants[id] = replace(w, doc=replace(w.doc, supersedes=(), keep_superseded=False), front=(), row_key=w.fingerprint)
                out.downgraded.add(id)
                out.held_back.update(dict.fromkeys(w.doc.supersedes, "retain_unsupported"))
                continue
            eligible = tuple(i for i in w.doc.supersedes if retain and i in remote and remote[i].state in HELD)
            narrow = _narrowed(w, wants, prev)
            sent = tuple(sorted({*prev, *(i for i in eligible if i not in narrow)}))   # the stored list is resent whole, whatever the old editions are now (E4 takes an absent id already in it)
            cut = tuple(i for i in w.doc.supersedes if i not in sent and i not in narrow)
            out.keeping.add(id)
            out.held_back.update(dict.fromkeys(narrow, "retain_labels_narrowed"))
        if cut or keep or narrow:
            out.wants[id] = replace(w, doc=replace(w.doc, supersedes=sent, keep_superseded=keep and bool(sent)), front=tuple(i for i in w.front if i in sent), row_key=w.fingerprint)
            if cut:
                out.dropped[id] = cut


def plan(wants: dict[str, Want], routed: set[str], remote: dict[str, RemoteDoc], retain: bool = False, modes: dict[str, bool] | None = None,
         sent: dict[str, tuple[str, ...]] | None = None) -> Plan:
    """wants: every wanted document; routed: the ids that belong on this provider; remote: its list, by id; retain: the provider keeps superseded editions now;
    modes: the keep (True) or erase decision already stored for each edition on this provider; sent: the supersedes list last sent to it for each keep edition."""
    out = Plan(unknown=sum(1 for i in remote if i not in wants))
    _for_provider(wants, routed, remote, retain, modes or {}, sent or {}, out)
    wants = out.wants
    for id, want in sorted(wants.items()):
        held = remote.get(id)
        if id not in routed:
            if held and held.superseded_by and held.state in LIVE:   # retained history: a route change may hold it, never erase it (E14)
                out.conflicts[id] = "retained_unrouted"
                log.warning("document.sync id=%s code=retained_unrouted: a replaced edition kept here is no longer routed here; left as it is for a person to decide", id)
                continue
            if want.by_link:   # a link alone never withdraws where the old id is not routed; a live copy there is unrouted (no tombstone) once the edition is not routed here or is confirmed here
                edition = wants.get(want.superseded_by or "")
                if held and held.state in ("indexed", "pending", "failed") and not (edition and edition.id in routed and not _confirmed(edition, remote)):
                    out.actions.append(Action(id, "unroute", None, "unrouted"))
                continue
            if held and held.state in ("indexed", "pending", "failed"):   # a withdrawn document whose route moved is withdrawn at the old provider too
                out.actions.append(Action(id, "delete", None, "not_withdrawn") if want.op == "delete" else Action(id, "unroute", None, "unrouted"))
            continue
        if want.op == "delete":
            _delete(out, want, wants, routed, remote, held)
        elif held is None:
            out.actions.append(Action(id, "put", None, "missing", plain=want.doc.keep_superseded))   # step one is never held back by a slow old edition
        elif want.doc.keep_superseded and _target_pending(want, remote) and not _in_step(want, held):
            out.predecessor.add(id)   # a retain PUT whose target is still pending is 422 (E4): wait until the target is indexed
        elif held.state == "withdrawn":
            out.conflicts[id] = "withdrawn_at_provider"
        elif held.state == "pending":
            out.waiting.add(id)
        elif held.state == "failed":
            out.actions.append(Action(id, "put", held.revision + 1, "failed"))
        elif want.doc.keep_superseded and held.record_sha256 is None:
            out.conflicts[id] = "retain_unverifiable"   # the provider names no record hash even when asked: its history cannot be confirmed
        elif _in_step(want, held):
            out.synced[id] = held
        else:
            out.actions.append(Action(id, "put", held.revision + 1, "drifted"))
    for id in out.downgraded & out.synced.keys():
        del out.synced[id]
        out.conflicts[id] = "retain_unsupported"   # the new edition is held, its history was never linked: a person decides
    out.actions.sort(key=lambda a: a.op == "put")   # stable: withdrawals first (after an outage they matter most), each group by id
    return out


def _target_pending(want: Want, remote: dict[str, RemoteDoc]) -> bool:
    return any(i in remote and remote[i].state == "pending" for i in want.doc.supersedes)


def _delete(out: Plan, want: Want, wants: dict[str, Want], routed: set[str], remote: dict[str, RemoteDoc], held: RemoteDoc | None) -> None:
    if held is not None and held.state == "withdrawn":
        out.synced[want.id] = held
        return
    if (code := out.held_back.get(want.id)) and held is not None:
        out.conflicts[want.id] = code   # never a delete: a tombstone cannot be undone
        return
    if want.by_link and held is None:
        out.not_held.add(want.id)   # a front-matter link withdraws what the provider holds: an id it never held gets no tombstone
        return
    edition = wants.get(want.superseded_by or "")
    if held and held.superseded_by and held.state in LIVE and edition and edition.op == "put" and edition.id not in routed:
        out.conflicts[want.id] = "retained_unrouted"   # retained history whose edition left this provider: a withdrawal here would erase it for good (E14)
        log.warning("document.sync id=%s code=retained_unrouted: a replaced edition kept here, whose edition is no longer routed here; left as it is for a person to decide", want.id)
        return
    if edition and edition.op == "put" and edition.id in routed and not (remote.get(edition.id) and _in_step(edition, remote[edition.id])):
        out.waiting.add(want.id)   # the edition's PUT withdraws this one in the same swap: a DELETE first would leave callers with neither
        return
    if edition and edition.op == "put" and edition.id in routed and edition.id in out.keeping and (
            want.id in edition.doc.supersedes or want.id in out.dropped.get(edition.id, ()) or held is None):   # the edition keeps it: a DELETE would erase the history
        if held is None:
            out.not_held.add(want.id)   # nothing to keep, and no tombstone
        elif held.state == "failed":
            out.conflicts[want.id] = "retain_target_failed"   # a failed record may hold an earlier live revision: a person looks, nothing is withdrawn
        elif held.state == "pending" or remote[edition.id].state == "pending":
            out.waiting.add(want.id)   # the link is made when the record commits: not a conflict yet
        elif held.state == "indexed" and held.superseded_by:
            out.synced[want.id] = held
        else:
            out.conflicts[want.id] = "retain_not_applied"   # the edition is in step but the provider did not link this one: a person looks
        return
    if held and held.superseded_by and held.state in LIVE:
        out.conflicts[want.id] = "retained_orphaned"   # a retained edition is erased only by a purge: a successor withdrawn or replaced does not revoke "keep its history" (E14)
        log.warning("document.sync id=%s code=retained_orphaned: a replaced edition kept here, whose edition is gone or not keeping it; left as it is for a person to decide", want.id)
        return
    if want.by_link and not (edition and edition.op == "put" and edition.id in routed and _confirmed(edition, remote)):
        out.conflicts[want.id] = "supersede_unconfirmed"   # the new edition is not confirmed here by its record hash: the old id stays, and a person is told
        return
    out.actions.append(Action(want.id, "delete", None, "missing" if held is None else "not_withdrawn"))
