"""The reconciler's diff: what a provider holds against what it should hold. Pure, so every drift case is a table row.

Never resurrects: a provider tombstone under an id Synapse wants is a conflict for a person, never a retry. Never deletes what Synapse
does not know: an id the provider holds that is in no folder is counted, not touched."""
from dataclasses import dataclass, field, replace

from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.sync.desired import Want


@dataclass(frozen=True)
class Action:
    id: str
    op: str   # "put", "delete" or "unroute" (a delete that keeps no tombstone: the id may come back)
    revision: int | None   # a put over a live record that differs: one more than the provider's, so it is neither stale nor a conflict
    reason: str   # missing, drifted, failed, not_withdrawn, unrouted


HELD = ("indexed", "pending", "withdrawn")   # an id in one of these states is held, or tombstoned by an earlier send: the only ones a supersedes may name


@dataclass
class Plan:
    wants: dict[str, Want] = field(default_factory=dict)   # the wants as this provider is sent them: supersedes cut to the ids it holds (use these, not the caller's)
    dropped: dict[str, tuple[str, ...]] = field(default_factory=dict)   # edition id -> the replaced ids this provider never held, left out of its PUT
    actions: list[Action] = field(default_factory=list)
    synced: dict[str, RemoteDoc] = field(default_factory=dict)   # id -> what the provider holds, for each document already in step
    conflicts: dict[str, str] = field(default_factory=dict)   # id -> fixed code: a person decides
    waiting: set[str] = field(default_factory=set)   # pending at the provider, or an old edition waiting for its edition
    not_held: set[str] = field(default_factory=set)   # a front-matter link's old id this provider does not hold: nothing to withdraw, and its status says so
    unknown: int = 0


def _in_step(want: Want, held: RemoteDoc) -> bool:
    return held.content_sha256 == want.doc.content_sha256 and (held.record_sha256 in (None, want.doc.record_sha256))


def _confirmed(edition: Want, remote: dict[str, RemoteDoc]) -> bool:
    """The provider holds the edition in step, and says so by its record hash (a provider that omits the hash confirms nothing)."""
    got = remote.get(edition.id)
    return bool(got and edition.doc and got.record_sha256 == edition.doc.record_sha256 and _in_step(edition, got))


def _for_provider(wants: dict[str, Want], remote: dict[str, RemoteDoc]) -> tuple[dict[str, Want], dict[str, tuple[str, ...]]]:
    """A PUT withdraws what its supersedes names, so a provider is sent only the ids it holds or has tombstoned: for an id it never held it would
    create a tombstone. Only front-matter ids are cut: a console withdrawal was approved by a person and is tombstoned anyway, so it stays in the one swap.
    The record hash is of what is sent, so the in-step test below compares this provider's record with its own."""
    out, dropped = dict(wants), {}
    for id, w in wants.items():
        if w.op == "put" and (cut := tuple(i for i in w.front if i not in remote or remote[i].state not in HELD)):
            sent = tuple(i for i in w.doc.supersedes if i not in cut)
            out[id], dropped[id] = replace(w, doc=replace(w.doc, supersedes=sent), front=tuple(i for i in w.front if i in sent), row_key=w.fingerprint), cut
    return out, dropped


def plan(wants: dict[str, Want], routed: set[str], remote: dict[str, RemoteDoc]) -> Plan:
    """wants: every wanted document; routed: the ids that belong on this provider; remote: its list, by id."""
    wants, dropped = _for_provider(wants, remote)
    out = Plan(wants, dropped, unknown=sum(1 for i in remote if i not in wants))
    for id, want in sorted(wants.items()):
        held = remote.get(id)
        if id not in routed:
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
            out.actions.append(Action(id, "put", None, "missing"))
        elif held.state == "withdrawn":
            out.conflicts[id] = "withdrawn_at_provider"
        elif held.state == "pending":
            out.waiting.add(id)
        elif held.state == "failed":
            out.actions.append(Action(id, "put", held.revision + 1, "failed"))
        elif _in_step(want, held):
            out.synced[id] = held
        else:
            out.actions.append(Action(id, "put", held.revision + 1, "drifted"))
    out.actions.sort(key=lambda a: a.op == "put")   # stable: withdrawals first (after an outage they matter most), each group by id
    return out


def _delete(out: Plan, want: Want, wants: dict[str, Want], routed: set[str], remote: dict[str, RemoteDoc], held: RemoteDoc | None) -> None:
    if held is not None and held.state == "withdrawn":
        out.synced[want.id] = held
        return
    if want.by_link and held is None:
        out.not_held.add(want.id)   # a front-matter link withdraws what the provider holds: an id it never held gets no tombstone
        return
    edition = wants.get(want.superseded_by or "")
    if edition and edition.op == "put" and edition.id in routed and not (remote.get(edition.id) and _in_step(edition, remote[edition.id])):
        out.waiting.add(want.id)   # the edition's PUT withdraws this one in the same swap: a DELETE first would leave callers with neither
        return
    if want.by_link and not (edition and edition.op == "put" and edition.id in routed and _confirmed(edition, remote)):
        out.conflicts[want.id] = "supersede_unconfirmed"   # the new edition is not confirmed here by its record hash: the old id stays, and a person is told
        return
    out.actions.append(Action(want.id, "delete", None, "missing" if held is None else "not_withdrawn"))
