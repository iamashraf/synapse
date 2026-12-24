"""The reconcile pass of the sync engine: what one pass does for one provider once it knows what the provider holds (split from engine.py).

A mixin: the engine supplies the store, the outbox, the sender, the clock and the epoch checks (_note, _stale, chain)."""
import logging
import os
from dataclasses import replace

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.router import RemoteProvider
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.outbox import (
    CONFLICT,
    SYNCED,
    WAITING_CODE,
    WAITING_TIMEOUT_CODE,
)
from synapse.knowledge.sync.plan import Plan, plan
from synapse.knowledge.sync.send import PENDING_MAX_S, RETRY_DOCUMENT_S

log = logging.getLogger("synapse.knowledge.sync")
MASS_UNROUTE_MIN, MASS_UNROUTE_FRACTION = 5, 0.25   # a full pass that would unroute at least this many documents, and more than this share of what the provider holds, is refused
ALLOW_SUPERSEDE = "KNOWLEDGE_SYNC_ALLOW_SUPERSEDE"   # set to 1 for one run to let an edition withdraw documents a front-matter link names: a tombstone is final
REFUSED = "supersede_refused"   # the fixed code of an edition (or a delete) held back for the allow
ALLOW_MASS_UNROUTE = "KNOWLEDGE_SYNC_ALLOW_MASS_UNROUTE"   # set to 1 to let one through, for a route change that is meant


class ReconcilePass:
    def _mass_unroute(self, p: RemoteProvider, pl: Plan, held: int) -> bool:
        """Whether a full pass would unroute so much that a wrong route table is likelier than a meant change. Refused loudly: nothing is deleted."""
        n = sum(1 for a in pl.actions if a.op == "unroute")
        if n < MASS_UNROUTE_MIN or n <= MASS_UNROUTE_FRACTION * held or os.environ.get(ALLOW_MASS_UNROUTE) == "1":
            return False
        log.error("document.sync provider=%s result=mass_unroute_refused unroutes=%d held=%d: nothing deleted; check the routes, or set %s=1 to allow it", p.name, n, held, ALLOW_MASS_UNROUTE)
        return True

    def unreviewed_withdrawals(self, want: Want, remote: dict) -> list[str]:
        """The ids this put, or this delete, would withdraw because of a front-matter link, that the provider does not hold withdrawn yet. A tombstone is
        final, so a run sends such an action only when ALLOW_SUPERSEDE is 1: the dry run listed the ids, and the person running it has looked."""
        if want.op == "put" and want.doc.keep_superseded:
            return []   # kept, not tombstoned: a retain can be undone, so no person has to allow it
        ids = want.front if want.op == "put" else ((want.id,) if want.by_link else ())
        return [] if os.environ.get(ALLOW_SUPERSEDE) == "1" else [i for i in ids if not (i in remote and remote[i].state == "withdrawn")]

    def _reconcile(self, p: RemoteProvider, wants: dict[str, Want], remote: dict, epoch: int, full: bool = False) -> Plan:
        mine = {i for i, w in wants.items() if p in self.chain(w)}
        remote = self._with_record_hashes(p, wants, remote)
        pl = plan(wants, mine, remote, p.retains(), self.outbox.modes(p.name), self.outbox.sent(p.name))
        for id, keep in pl.decided.items():   # keep or erase is decided once for an edition and a provider, and kept: a capabilities change later never changes it (E20)
            self.outbox.set_mode(id, p.name, keep)
        wants = pl.wants   # this provider's own records: the supersedes cut to what it holds
        if full and self._mass_unroute(p, pl, len(remote)):
            pl.actions = [a for a in pl.actions if a.op != "unroute"]   # withdrawals and puts still go
        now = self.clock()
        for id, held in pl.synced.items():
            row = self.outbox.get(id, p.name)
            if not (row and row.state == SYNCED and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.synced(id, p.name, wants[id].op, wants[id].fingerprint, held.index_version, held.withdrawn_index_version or "")
        stored = self.outbox.sent(p.name)
        for id in pl.keeping & pl.synced.keys():   # in step with no stored list (an outbox that predates it): the list its record holds is stored, so it survives the old editions going
            if id not in stored and wants[id].doc.supersedes:
                self.outbox.set_sent(id, p.name, wants[id].doc.supersedes)
        for id in pl.not_held:   # nothing to withdraw there: synced, so the status reads "not held here", never pending
            row = self.outbox.get(id, p.name)
            if not (row and row.state == SYNCED and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.synced(id, p.name, wants[id].op, wants[id].fingerprint, "")
        for id, code in pl.conflicts.items():   # the log line below is once per change: the row is current after the first pass
            row = self.outbox.get(id, p.name)
            if not (row and row.state == CONFLICT and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.failed(id, p.name, wants[id].op, wants[id].fingerprint, code, now if code == "supersede_unconfirmed" else now + RETRY_DOCUMENT_S, conflict=True)   # unconfirmed: due when its edition is confirmed, as a refusal is when the allow comes
                log.error("document.sync provider=%s id=%s result=conflict code=%s: a person decides", p.name, id, code)
        for id in pl.waiting:
            if self._note(p, wants[id], epoch) and wants[id].op == "put":
                self.sender.wait(p, wants[id])   # an async provider's record: looked at again, and given up on after PENDING_MAX_S
        for id in pl.predecessor:   # its history is not indexed yet: not an async failure of the new edition, but not for ever either
            if self._note(p, wants[id], epoch):
                self._wait_for_predecessor(p, wants[id], now)
        for a in pl.actions:
            want = wants[a.id]
            if self._stale(a.id, epoch):
                continue   # a commit changed this document since the snapshot: the next pass plans it again
            if a.op != "unroute" and (ids := self.unreviewed_withdrawals(want, remote)) and self._note(p, want, epoch):
                self.outbox.failed(a.id, p.name, want.op, want.fingerprint, REFUSED, now)   # failed, so a stale synced row never hides it; due at once when the allow comes
                if (key := (p.name, a.id, want.fingerprint, tuple(ids))) not in self._refused:
                    self._refused.add(key)
                    log.error("document.sync provider=%s id=%s result=supersede_refused ids=%s: this edition is not sent; check the front-matter links, or set %s=1", p.name, a.id, ",".join(ids), ALLOW_SUPERSEDE)
                continue
            if a.op != "unroute":
                if not self._note(p, want, epoch):
                    continue
                row = self.outbox.get(a.id, p.name)
                if row and row.next_at > now:
                    continue   # backing off
            if a.plain:   # step one of a retain edition: its record is not in step yet, so the row stays pending until the next pass sends the history
                state = self.sender.send(p, replace(want, doc=replace(want.doc, supersedes=(), keep_superseded=False)), a)
                if state == "synced":
                    self.outbox.retry(a.id, p.name, want.op, want.fingerprint, "retain_pending", now)
            else:
                self.sender.send(p, want, a)
        return pl

    def _with_record_hashes(self, p: RemoteProvider, wants: dict[str, Want], remote: dict) -> dict:
        """A provider that leaves the record hash out of its list is asked for it once for each retain edition and revision: its history is part of that hash (v0.4 I2)."""
        if not p.retains():
            return remote
        out = dict(remote)
        for key in [k for k in self._hashes if k[0] == p.name and k[1] not in remote]:
            del self._hashes[key]
        for id, held in remote.items():
            if held.record_sha256 is None and held.state == "indexed" and (w := wants.get(id)) and w.op == "put" and w.doc.supersedes:
                if (got := self._hashes.get((p.name, id))) and got.revision == held.revision:
                    out[id] = replace(held, record_sha256=got.record_sha256)
                    continue
                try:
                    out[id] = self._hashes[p.name, id] = p.ingest.get(id) or held
                except IngestError:
                    pass   # the next pass asks again: the edition stays unconfirmed meanwhile
        return out

    def _wait_for_predecessor(self, p: RemoteProvider, want: Want, now: float) -> None:
        """A retain edition waits for its old editions to be indexed (E4). One that never are is a conflict for a person after PENDING_MAX_S, not a silent wait."""
        if self.outbox.gave_up(want.id, p.name, "put", want.fingerprint):
            return   # given up on: the conflict stays until the old edition's state changes and the plan sends the PUT, so the console never flips back to pending
        self.outbox.retry(want.id, p.name, "put", want.fingerprint, WAITING_CODE, now)
        row = self.outbox.get(want.id, p.name)
        if row and row.since and now - row.since > PENDING_MAX_S:
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, WAITING_TIMEOUT_CODE, now, conflict=True)   # due at once: the PUT goes the pass the old edition is indexed
            log.error("document.sync provider=%s id=%s result=conflict code=%s: an old edition is not indexed there; a person decides", p.name, want.id, WAITING_TIMEOUT_CODE)
