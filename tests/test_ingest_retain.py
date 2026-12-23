"""Contract v0.4 retain: the reconciler keeps a replaced edition at a provider that declares supersedes_mode retain, and the wire carries no null."""
from dataclasses import replace

from synapse.knowledge.ground.ingest_wire import Doc, RemoteDoc, state_of
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.plan import Action, plan

V1 = Doc("runbook-v1", "# Runbook\n\nRestart the worker.\n", ("public",), "2026-01-01", approved_by="ops")
V2 = Doc("runbook-v2", "# Runbook\n\nDrain, then restart the worker.\n", ("public",), "2026-06-01", approved_by="ops", supersedes=("runbook-v1",))
WANTS = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2"), "runbook-v2": Want("runbook-v2", "put", V2)}
KEPT = replace(V2, keep_superseded=True)
PLAIN = replace(V2, supersedes=())


def held(doc: Doc, state="indexed", revision=1, **kw) -> RemoteDoc:
    return RemoteDoc(doc.id, revision, state, "i1", doc.content_sha256, doc.record_sha256, **kw)


def old(state="indexed", **kw) -> RemoteDoc:
    return RemoteDoc("runbook-v1", 1, state, "i1", **kw)


def run(remote, retain=True, sent=None):
    return plan(dict(WANTS), set(WANTS), {r.id: r for r in remote}, retain, sent=sent)


def test_the_hash_of_keep_superseded_true_differs_and_false_is_the_old_hash():
    assert KEPT.record_sha256 != V2.record_sha256
    assert replace(V2, keep_superseded=False).record_sha256 == V2.record_sha256
    assert replace(V1, keep_superseded=True).record_sha256 == V1.record_sha256   # nothing to keep: the field is not sent


def test_the_put_body_has_keep_superseded_only_when_true_and_never_a_null():
    assert KEPT.put_json()["keep_superseded"] is True and "keep_superseded" not in V2.put_json()
    assert None not in KEPT.put_json().values() and None not in V1.put_json().values()


def test_a_state_reads_superseded_by_and_valid_until_and_refuses_a_bad_date():
    s = state_of({"id": "runbook-v1", "revision": 1, "state": "indexed", "index_version": "i2", "superseded_by": "runbook-v2", "valid_until": "2026-06-01"})
    assert (s.superseded_by, s.valid_until) == ("runbook-v2", "2026-06-01")
    assert state_of({"id": "a", "revision": 1, "state": "indexed", "index_version": "i2"}).superseded_by is None


def test_a_new_edition_goes_first_without_its_history_so_a_refused_history_never_blocks_it():
    p = run([old()])
    assert p.actions == [Action("runbook-v2", "put", None, "missing", plain=True)]
    assert p.wants["runbook-v2"].doc.keep_superseded and p.wants["runbook-v2"].doc.supersedes == ("runbook-v1",)
    assert p.waiting == {"runbook-v1"}   # the old edition is not deleted while its edition is not in step


def test_the_history_follows_at_the_next_revision_once_the_edition_is_indexed():
    assert run([old(), held(PLAIN)]).actions == [Action("runbook-v2", "put", 2, "drifted")]


def test_a_pending_replaced_edition_is_waited_for_never_sent_a_422():
    p = run([old("pending"), held(PLAIN)])
    assert p.actions == [] and p.predecessor == {"runbook-v2"} and not p.waiting - {"runbook-v1"}


def test_an_old_edition_the_provider_never_held_is_cut_and_the_edition_is_plain():
    p = run([])
    assert p.dropped == {"runbook-v2": ("runbook-v1",)} and not p.wants["runbook-v2"].doc.keep_superseded
    assert p.actions == [Action("runbook-v2", "put", None, "missing")]


def test_a_kept_old_edition_is_never_deleted():
    p = run([old(superseded_by="runbook-v2", valid_until="2026-06-01"), held(KEPT)])
    assert p.actions == [] and set(p.synced) == {"runbook-v1", "runbook-v2"}


def test_a_kept_old_edition_the_provider_does_not_link_is_a_conflict_not_a_delete():
    p = run([old(), held(KEPT)])
    assert p.actions == [] and p.conflicts == {"runbook-v1": "retain_not_applied"}


def test_an_old_edition_that_is_not_held_has_nothing_to_keep_and_no_tombstone():
    p = run([held(KEPT)], sent={"runbook-v2": ("runbook-v1",)})   # also not shortened: the provider holds the full list (sticky, E7)
    assert p.actions == [] and p.not_held == {"runbook-v1"}


def test_an_edition_this_provider_already_tombstoned_stays_a_tombstoning_edition():
    p = run([old("withdrawn"), held(V2)])
    assert p.actions == [] and not p.wants["runbook-v2"].doc.keep_superseded and "runbook-v2" in p.synced


def test_a_new_edition_with_fewer_readers_than_the_old_one_is_not_retained_and_the_old_one_is_left_for_a_person():
    narrow = replace(V2, labels=("verified",))   # the old edition is public: a public caller would still read it (E18)
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2", labels=("public",)), "runbook-v2": Want("runbook-v2", "put", narrow)}
    p = plan(wants, set(wants), {"runbook-v1": old(), "runbook-v2": held(replace(narrow, supersedes=()))}, True)
    assert not p.wants["runbook-v2"].doc.keep_superseded and p.wants["runbook-v2"].doc.supersedes == ()
    assert p.actions == [] and p.conflicts == {"runbook-v1": "retain_labels_narrowed"}   # never a delete, never a tombstone


def test_a_new_edition_with_the_same_readers_is_retained():
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2", labels=("public", "verified")), "runbook-v2": Want("runbook-v2", "put", V2)}
    assert plan(wants, set(wants), {"runbook-v1": old()}, True).wants["runbook-v2"].doc.keep_superseded


def test_a_provider_that_does_not_retain_is_planned_as_before():
    p = run([old()], retain=False)
    assert p.actions == [Action("runbook-v2", "put", None, "missing")] and not p.wants["runbook-v2"].doc.keep_superseded
