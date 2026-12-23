"""The reconciler's diff, one row per drift case."""
from synapse.knowledge.ground.ingest_wire import Doc, RemoteDoc
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.plan import Action, plan

DOC = Doc("fees", "# Fees\n\nTwelve.\n", ("public",), "2026-01-01", approved_by="gov-team")


def put(id="fees", doc=None) -> Want:
    return Want(id, "put", doc or Doc(id, DOC.text, DOC.labels, DOC.effective_date, approved_by="gov-team"))


def delete(id="old", by=None) -> Want:
    return Want(id, "delete", superseded_by=by)


def held(w: Want, state="indexed", revision=1, **kw) -> RemoteDoc:
    base = dict(content_sha256=w.doc.content_sha256, record_sha256=w.doc.record_sha256) if w.doc else {}
    return RemoteDoc(w.id, revision, state, "v1", **(base | kw))


def run(wants, remote=(), routed=None):
    ws = {w.id: w for w in wants}
    return plan(ws, set(ws) if routed is None else routed, {r.id: r for r in remote})


def test_a_document_the_provider_does_not_hold_is_put():
    assert run([put()]).actions == [Action("fees", "put", None, "missing")]


def test_a_document_in_step_is_left_alone():
    p = run([put()], [held(put())])
    assert p.actions == [] and set(p.synced) == {"fees"}


def test_a_changed_record_is_put_one_revision_above_the_providers():
    w = put()
    assert run([w], [held(w, revision=4, record_sha256="f" * 64)]).actions == [Action("fees", "put", 5, "drifted")]
    assert run([w], [held(w, revision=2, content_sha256="e" * 64)]).actions == [Action("fees", "put", 3, "drifted")]


def test_a_provider_that_reports_no_record_hash_is_compared_on_the_content_alone():
    w = put()
    assert run([w], [held(w, record_sha256=None)]).actions == []


def test_a_failed_record_is_put_again_one_revision_up():
    w = put()
    assert run([w], [held(w, state="failed", revision=2)]).actions == [Action("fees", "put", 3, "failed")]


def test_a_pending_record_is_waited_for_not_put_again():
    w = put()
    p = run([w], [held(w, state="pending")])
    assert p.actions == [] and p.waiting == {"fees"}


def test_a_tombstone_under_an_approved_id_is_a_conflict_never_a_resurrection():
    w = put()
    p = run([w], [held(w, state="withdrawn")])
    assert p.actions == [] and p.conflicts == {"fees": "withdrawn_at_provider"}


def test_a_withdrawn_document_is_deleted_when_the_provider_holds_it_or_does_not_know_it():
    old = delete()
    assert run([old], [RemoteDoc("old", 1, "indexed", "v1")]).actions == [Action("old", "delete", None, "not_withdrawn")]
    assert run([old]).actions == [Action("old", "delete", None, "missing")]


def test_a_withdrawn_document_the_provider_has_tombstoned_is_in_step():
    p = run([delete()], [RemoteDoc("old", 1, "withdrawn", "v1", withdrawn_index_version="v2")])
    assert p.actions == [] and p.synced["old"].withdrawn_index_version == "v2"


def test_an_old_edition_waits_for_its_edition_and_is_then_withdrawn_by_the_edition_itself():
    new, old = put("fees-2027"), delete("fees-2026", "fees-2027")
    waiting = run([new, old], [RemoteDoc("fees-2026", 1, "indexed", "v1")])
    assert [a.id for a in waiting.actions] == ["fees-2027"] and waiting.waiting == {"fees-2026"}
    done = run([new, old], [held(new), RemoteDoc("fees-2026", 0, "withdrawn", "v2", withdrawn_index_version="v2")])
    assert done.actions == [] and set(done.synced) == {"fees-2027", "fees-2026"}


def test_an_old_edition_is_deleted_at_once_when_its_edition_is_not_routed_here():
    new, old = put("fees-2027"), delete("fees-2026", "fees-2027")
    assert [a.id for a in run([new, old], [], routed={"fees-2026"}).actions] == ["fees-2026"]


def test_an_id_that_left_the_route_is_unrouted_and_one_never_there_is_ignored():
    w = put()
    assert run([w], [held(w)], routed=set()).actions == [Action("fees", "unroute", None, "unrouted")]
    assert run([w], [], routed=set()).actions == []
    assert run([w], [held(w, state="withdrawn")], routed=set()).actions == []


def test_a_linked_old_id_live_at_a_provider_it_is_not_routed_to_is_unrouted_not_withdrawn():
    new, old = put("fees"), Want("fees-2025", "delete", superseded_by="fees", by_link=True)
    live = RemoteDoc("fees-2025", 1, "indexed", "v1")
    assert run([new, old], [live], routed=set()).actions == [Action("fees-2025", "unroute", None, "unrouted")]   # the edition is not routed here
    assert run([new, old], [live, held(new)], routed={"fees"}).actions == [Action("fees-2025", "unroute", None, "unrouted")]   # the edition is confirmed here
    assert run([new, old], [live], routed={"fees"}).actions != [Action("fees-2025", "unroute", None, "unrouted")]   # the edition is routed here and not yet there
    assert run([new, old], [], routed=set()).actions == [] and run([new, old], [RemoteDoc("fees-2025", 1, "withdrawn", "v1")], routed=set()).actions == []


def test_a_withdrawn_id_still_live_at_a_provider_it_left_is_deleted_there_too():
    assert [(a.id, a.op) for a in run([delete()], [RemoteDoc("old", 1, "indexed", "v1")], routed=set()).actions] == [("old", "delete")]   # withdrawn, so the old provider keeps a tombstone


def test_after_an_outage_withdrawals_go_out_before_new_puts_and_each_document_keeps_its_own_order():
    ws = [put("a"), put("b"), delete("z"), put("c"), delete("m")]
    remote = [RemoteDoc("z", 1, "indexed", "v1"), RemoteDoc("m", 1, "indexed", "v1")]
    acts = run(ws, remote).actions
    assert [(a.id, a.op) for a in acts] == [("m", "delete"), ("z", "delete"), ("a", "put"), ("b", "put"), ("c", "put")]   # deletes first, then puts, each by id


def test_a_withdrawn_id_the_old_provider_holds_as_a_tombstone_is_left_alone():
    assert run([delete()], [RemoteDoc("old", 1, "withdrawn", "v1")], routed=set()).actions == []


def test_ids_only_the_provider_holds_are_counted_and_never_touched():
    p = run([put()], [held(put()), RemoteDoc("bank-doc", 1, "indexed", "v1"), RemoteDoc("other", 1, "withdrawn", "v1")])
    assert p.actions == [] and p.unknown == 2


def test_a_superseded_bank_edition_is_never_put_and_waits_for_its_new_edition():
    p = run([put("fees"), delete("fees-2025", by="fees")])
    assert p.actions == [Action("fees", "put", None, "missing")] and p.waiting == {"fees-2025"}


# --- supersedes per provider: only ids it holds or has tombstoned ---

def edition(*old, front=None) -> Want:
    w = put("fees", Doc("fees", DOC.text, DOC.labels, DOC.effective_date, approved_by="gov-team", supersedes=tuple(old)))
    return Want(w.id, "put", w.doc, front=tuple(front if front is not None else old))


def test_an_old_id_the_provider_never_held_is_dropped_from_the_put_and_from_the_hash():
    w = edition("old")
    p = run([w, Want("old", "delete", superseded_by="fees", by_link=True)], [])
    assert p.wants["fees"].doc.supersedes == () and p.wants["fees"].front == () and p.dropped == {"fees": ("old",)}
    assert p.wants["fees"].doc.record_sha256 == edition().doc.record_sha256 and p.actions == [Action("fees", "put", None, "missing")]


def test_an_old_id_the_provider_holds_live_pending_or_tombstoned_stays_in_the_put():
    for state in ("indexed", "pending", "withdrawn"):
        p = run([edition("old")], [RemoteDoc("old", 1, state, "v1")])
        assert p.wants["fees"].doc.supersedes == ("old",) and p.dropped == {} and p.wants["fees"].front == ("old",)
    assert run([edition("old")], [RemoteDoc("old", 1, "failed", "v1")]).dropped == {"fees": ("old",)}   # a failed record is not live: nothing to withdraw


def test_the_provider_in_step_with_the_filtered_record_is_synced_and_the_sent_ids_are_split_per_id():
    kept = edition("held")
    p = run([edition("held", "never")], [held(kept), RemoteDoc("held", 1, "withdrawn", "v1")])
    assert p.actions == [] and "fees" in p.synced and p.dropped == {"fees": ("never",)}
    assert run([edition("held", "never")], [held(edition("held", "never"), revision=3), RemoteDoc("held", 1, "indexed", "v1")]).actions == [Action("fees", "put", 4, "drifted")]


def test_the_row_key_of_a_filtered_want_is_the_one_of_the_unfiltered_want():
    w = edition("old")
    assert run([w], []).wants["fees"].fingerprint == w.fingerprint


def test_a_linked_old_id_the_provider_never_held_is_not_deleted_when_its_edition_is_in_step():
    old = Want("old", "delete", superseded_by="fees", by_link=True)
    new = edition()
    p = run([new, old], [held(new)])
    assert p.actions == [] and p.conflicts == {} and p.waiting == set()


def test_a_plain_withdrawal_of_an_id_the_provider_never_held_is_still_a_delete():
    assert run([Want("old", "delete", superseded_by="fees")], []).actions == [Action("old", "delete", None, "missing")]
