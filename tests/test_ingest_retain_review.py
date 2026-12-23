
"""Review fixes for the contract v0.4 retain sync: history is never erased by a route change, a capabilities change or a shortened list. Neutral content."""
import asyncio
import copy
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from ingest_fakes import IngestFake
from ingest_harness import Harness
from test_ingest_retain import KEPT, PLAIN, V2, WANTS, held, old

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import Doc, RemoteDoc
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.outbox import CONFLICT, PENDING
from synapse.knowledge.sync.plan import Action, plan

V1_LINKED = old(superseded_by="runbook-v2")
RETAIN = {"supports": {"ingest": True, "ingest_async": False, "include_superseded": True, "supersedes_mode": "retain"}}


def run(remote, retain=True, routed=None, modes=None, wants=None, sent=None):
    w = wants or dict(WANTS)
    return plan(w, set(w) if routed is None else routed, {r.id: r for r in remote}, retain, modes, sent)


def no_erase(p):
    return not [a for a in p.actions if a.op in ("delete", "unroute")]


@pytest.mark.parametrize("by_link", [False, True])
def test_a_retained_edition_no_longer_routed_here_is_never_deleted_or_unrouted(by_link):
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2", by_link=by_link), "runbook-v2": WANTS["runbook-v2"]}
    p = run([V1_LINKED, held(KEPT)], routed={"runbook-v2"}, wants=wants)
    assert no_erase(p) and p.conflicts == {"runbook-v1": "retained_unrouted"}


def test_an_old_edition_that_was_never_retained_is_still_unrouted_as_before():
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2", by_link=True), "runbook-v2": WANTS["runbook-v2"]}
    p = run([old(), held(V2)], routed={"runbook-v2"}, wants=wants, retain=False)
    assert [a.op for a in p.actions] == ["unroute"]


def test_a_downgrade_between_the_steps_is_a_conflict_and_never_a_tombstone_put():
    p = run([old(), held(PLAIN)], retain=False, modes={"runbook-v2": True})
    assert not p.actions and p.conflicts == {"runbook-v2": "retain_unsupported", "runbook-v1": "retain_unsupported"}


def test_a_downgrade_after_step_two_changes_nothing():
    p = run([V1_LINKED, held(KEPT)], retain=False, modes={"runbook-v2": True}, sent={"runbook-v2": ("runbook-v1",)})
    assert not p.actions and not p.conflicts and set(p.synced) == {"runbook-v1", "runbook-v2"}


def test_an_edition_sent_as_a_tombstone_stays_one_when_the_provider_starts_to_retain():
    p = run([held(V2)], retain=True, modes={"runbook-v2": False})
    assert p.wants["runbook-v2"].doc.keep_superseded is False and set(p.synced) == {"runbook-v2"}


def test_the_decision_is_made_once_and_handed_back_for_the_outbox():
    assert run([], retain=True).decided == {"runbook-v2": True}
    assert run([], retain=False).decided == {"runbook-v2": False}
    assert run([], retain=False, modes={"runbook-v2": True}).decided == {}


V0 = Doc("runbook-v0", "# Runbook\n\nOlder.\n", ("public",), "2025-06-01", approved_by="ops")
V3 = Doc("runbook-v3", "# Runbook\n\nDrain, check, then restart.\n", ("public",), "2026-09-01", approved_by="ops", supersedes=("runbook-v0", "runbook-v1"))


def test_a_list_that_was_cut_once_is_never_shortened_later():
    sent = replace(V3, supersedes=("runbook-v1",), keep_superseded=True)   # P never held v0: it was sent only v1
    p = run([held(sent)], wants={"runbook-v3": Want("runbook-v3", "put", V3)}, modes={"runbook-v3": True}, sent={"runbook-v3": ("runbook-v1",)})
    assert not p.actions and set(p.synced) == {"runbook-v3"}


def test_a_list_is_never_sent_empty_over_a_record_that_kept_history():
    sent = replace(V3, supersedes=("runbook-v1",), keep_superseded=True)
    p = run([held(sent), old()], wants={"runbook-v3": Want("runbook-v3", "put", V3)}, modes={"runbook-v3": True}, sent={"runbook-v3": ("runbook-v1",)})
    assert not [a for a in p.actions if a.op == "put" and not p.wants[a.id].doc.keep_superseded]


def test_a_pending_old_edition_does_not_hold_back_the_first_step():
    p = run([old("pending")])
    assert p.actions == [Action("runbook-v2", "put", None, "missing", plain=True)] and not p.predecessor


def test_a_pending_old_edition_holds_back_only_the_second_step():
    p = run([old("pending"), held(PLAIN)])
    assert p.predecessor == {"runbook-v2"} and not p.actions


def test_an_edition_still_pending_is_no_false_retain_not_applied():
    p = run([old(), held(KEPT, state="pending")])
    assert not p.conflicts and "runbook-v1" in p.waiting
    assert run([old(), held(KEPT)]).conflicts == {"runbook-v1": "retain_not_applied"}


def test_a_failed_old_edition_is_a_conflict_and_never_a_withdrawn_delete():
    p = run([old("failed"), held(PLAIN)], modes={"runbook-v2": True})
    assert no_erase(p) and p.conflicts == {"runbook-v1": "retain_target_failed"}


def test_a_record_hash_the_provider_omits_is_not_taken_as_in_step():
    p = run([old(), replace(held(PLAIN), record_sha256=None)])
    assert p.conflicts == {"runbook-v2": "retain_unverifiable"}


SUCCESSOR_GONE = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2"), "runbook-v2": WANTS["runbook-v2"]}


@pytest.mark.parametrize("by_link", [False, True])
def test_a_route_change_that_moves_only_the_edition_never_erases_the_retained_old_one(by_link):   # NB1
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2", by_link=by_link), "runbook-v2": WANTS["runbook-v2"]}
    p = run([V1_LINKED, held(KEPT)], routed={"runbook-v1"}, wants=wants, modes={"runbook-v2": True})
    assert not [a for a in p.actions if a.id == "runbook-v1"] and p.conflicts == {"runbook-v1": "retained_unrouted"}   # v2 itself is unrouted, as its route moved


@pytest.mark.parametrize("state", ["pending", "failed"])
@pytest.mark.parametrize("routed", [{"runbook-v2"}, {"runbook-v1"}])
def test_a_retained_old_edition_that_is_not_indexed_is_never_erased_by_a_route_change(state, routed):   # NB2
    p = run([old(state, superseded_by="runbook-v2"), held(KEPT)], routed=routed, wants=SUCCESSOR_GONE, modes={"runbook-v2": True})
    assert not [a for a in p.actions if a.id == "runbook-v1"] and p.conflicts == {"runbook-v1": "retained_unrouted"}


def test_an_edited_edition_is_resent_the_list_it_was_sent_though_every_old_edition_is_gone():   # NM1, failure 1
    edited = replace(V2, text="# Runbook\n\nDrain, check, then restart the worker.\n")
    p = run([held(KEPT)], wants={"runbook-v2": Want("runbook-v2", "put", edited)}, modes={"runbook-v2": True}, sent={"runbook-v2": ("runbook-v1",)})
    assert p.actions == [Action("runbook-v2", "put", 2, "drifted")]
    assert p.wants["runbook-v2"].doc.supersedes == ("runbook-v1",) and p.wants["runbook-v2"].doc.keep_superseded


def test_an_edited_edition_keeps_the_cut_list_it_was_sent_when_one_old_edition_is_gone():   # NM1, failure 2
    sent = replace(V3, keep_superseded=True)
    edited = replace(V3, text="# Runbook\n\nThird, edited.\n")
    p = run([held(sent), old(superseded_by="runbook-v3")], wants={"runbook-v3": Want("runbook-v3", "put", edited)}, modes={"runbook-v3": True},
            sent={"runbook-v3": ("runbook-v0", "runbook-v1")})   # v0 is gone at P: the list is still resent whole
    assert p.wants["runbook-v3"].doc.supersedes == ("runbook-v0", "runbook-v1")


def test_a_downgrade_after_a_partial_step_two_resends_only_what_was_sent():   # m-new-1
    p = run([held(replace(V3, supersedes=("runbook-v1",), keep_superseded=True)), old(superseded_by="runbook-v3"), RemoteDoc("runbook-v0", 1, "indexed", "i1")],
            retain=False, wants={"runbook-v3": Want("runbook-v3", "put", V3)}, modes={"runbook-v3": True}, sent={"runbook-v3": ("runbook-v1",)})
    assert not p.actions and p.wants["runbook-v3"].doc.supersedes == ("runbook-v1",)


def test_a_lost_outbox_row_does_not_turn_an_edited_retain_edition_into_a_tombstoning_one():   # m-new-2
    edited = replace(V2, text="# Runbook\n\nDrain, check, then restart the worker.\n")
    p = run([V1_LINKED, held(KEPT)], wants={"runbook-v2": Want("runbook-v2", "put", edited)})   # no stored mode, no stored list
    assert p.decided == {"runbook-v2": True} and p.wants["runbook-v2"].doc.keep_superseded


@pytest.fixture
def fake():
    f = IngestFake(caps=copy.deepcopy(RETAIN))
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = Harness(tmp_path, fake)
    yield x
    x.close()


def edition(h):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])


def puts(fake, id):
    return [json.loads(c[3]) for c in fake.calls("PUT", f"/v1/documents/{id}") if "dry_run" not in c[1]]


def test_the_keep_decision_is_stored_when_the_edition_is_first_planned(h):
    edition(h)
    assert h.outbox.modes("p0") == {"runbook-v2": True}


def test_a_capabilities_change_after_both_steps_sends_nothing_and_erases_nothing(h, fake):
    edition(h)
    before = len(fake.calls())
    fake.caps["supports"]["supersedes_mode"] = "tombstone"
    asyncio.run(h.providers["p0"].refresh_caps())
    h.tick()
    assert not any(c[0] == "DELETE" for c in fake.calls()) and not fake.tombstones and "runbook-v1" in fake.docs
    assert [c for c in fake.calls()[before:] if c[0] == "PUT" and "dry_run" not in c[1]] == []


def test_a_downgrade_before_step_two_raises_a_conflict_and_sends_no_tombstone(tmp_path):
    f = IngestFake(caps=copy.deepcopy(RETAIN))
    h = Harness(tmp_path, f)
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.outbox.set_mode("runbook-v2", "p0", True)   # decided at approval, step one not yet sent
    f.caps["supports"]["supersedes_mode"] = "tombstone"
    asyncio.run(h.providers["p0"].refresh_caps())
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()
    assert not f.tombstones and not any(c[0] == "DELETE" for c in f.calls()) and "runbook-v1" in f.docs
    assert all("supersedes" not in b for b in puts(f, "runbook-v2"))
    assert h.row("runbook-v1").state == CONFLICT and h.row("runbook-v1").code == "retain_unsupported"
    h.close()
    f.close()


def test_a_waiting_on_predecessor_gives_up_into_a_conflict_after_the_deadline(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    fake.docs["runbook-v1"]["state"] = "pending"
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()   # step one went; step two waits for v1
    assert h.row("runbook-v2").code == "waiting_on_predecessor" and h.row("runbook-v2").state == PENDING
    h.now[0] += 1000.0
    h.tick()
    assert h.row("runbook-v2").state == CONFLICT and h.row("runbook-v2").code == "predecessor_timeout"
    assert not fake.tombstones and "runbook-v1" in fake.docs


def test_a_422_for_a_target_that_is_not_linked_yet_is_tried_again_next_tick_not_in_an_hour(h):
    want = replace(WANTS["runbook-v2"], doc=KEPT)
    h.engine.sender._failed(h.providers["p0"], want, Action("runbook-v2", "put", 2, "drifted"), IngestError("invalid", 422, field="supersedes"))
    row = h.row("runbook-v2")
    assert row.state == PENDING and row.next_at <= h.now[0] + 60


def test_a_422_about_another_field_is_still_a_document_failure(h):
    want = replace(WANTS["runbook-v2"], doc=KEPT)
    h.engine.sender._failed(h.providers["p0"], want, Action("runbook-v2", "put", 2, "drifted"), IngestError("invalid", 422, field="text"))
    assert h.row("runbook-v2").state == "failed"


def test_a_provider_that_omits_the_record_hash_in_its_list_still_gets_step_two(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    real = h.providers["p0"].ingest.list_documents
    h.providers["p0"].ingest.list_documents = lambda **kw: [replace(d, record_sha256=None) for d in real(**kw)]
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    with h.store.lock:
        h.engine.note(["runbook-v1", "runbook-v2"])
    h.tick()
    assert fake.docs["runbook-v1"].get("superseded_by") == "runbook-v2" and h.row("runbook-v1").state != CONFLICT


def test_the_fake_refuses_a_shorter_list_over_a_retained_record_and_a_tombstone_put_over_a_retained_edition(h, fake):
    edition(h)
    api = h.providers["p0"].ingest
    with pytest.raises(IngestError) as e:   # E7: the later revision drops keep_superseded
        api.put(replace(V2, supersedes=("runbook-v1",)), revision=3)
    assert e.value.status == 422
    third = Doc("runbook-v3", "# Runbook\n\nThird.\n", ("public",), "2026-09-01", approved_by="ops", supersedes=("runbook-v1",))
    with pytest.raises(IngestError) as e:   # E5: a tombstone PUT naming v1, which v2 retains
        api.put(third)
    assert e.value.status == 409


def test_an_edited_edition_is_sent_again_with_its_whole_list_after_the_old_editions_are_gone(h, fake):   # NM1 end to end
    edition(h)
    h.tick()
    assert h.outbox.sent("p0") == {"runbook-v2": ("runbook-v1",)}
    del fake.docs["runbook-v1"]   # the provider lost the old edition
    h.approve("runbook-v2", title="Runbook", body="Drain, check, then restart the worker.")
    h.commit(["runbook-v2"])
    h.tick()
    last = puts(fake, "runbook-v2")[-1]
    assert last["supersedes"] == ["runbook-v1"] and last["keep_superseded"] is True and h.row("runbook-v2").state == "synced"


def test_a_front_matter_link_is_kept_end_to_end_and_never_tombstoned(h, fake):   # m9: the engine path of a front-matter edition
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n", title="Runbook", body="Restart the worker.")   # the link is added later
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    newer = h.store.approved / "runbook-v2.md"
    newer.write_text(newer.read_text(encoding="utf-8").replace("2026-01-01", "2026-06-01"), encoding="utf-8")   # a link needs the newer edition
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()
    h.tick()
    assert not fake.tombstones and fake.docs["runbook-v1"].get("superseded_by") == "runbook-v2" and h.row("runbook-v2").state == "synced"


def test_a_provider_that_keeps_refusing_the_history_ends_in_a_conflict_not_an_endless_retry(h):   # m1 limit
    want, act = replace(WANTS["runbook-v2"], doc=KEPT), Action("runbook-v2", "put", 2, "drifted")
    refuse = IngestError("invalid", 422, field="supersedes")
    assert h.engine.sender._failed(h.providers["p0"], want, act, refuse) == "pending"
    h.now[0] += 1000.0
    assert h.engine.sender._failed(h.providers["p0"], want, act, refuse) == "conflict"
    assert h.row("runbook-v2").state == CONFLICT and h.row("runbook-v2").code == "predecessor_timeout"


def test_a_predecessor_conflict_stays_a_conflict_for_as_long_as_the_old_edition_is_not_indexed(h, fake):   # m-new-5
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    fake.docs["runbook-v1"]["state"] = "pending"
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()
    h.now[0] += 1000.0
    h.tick()
    for _ in range(3):
        h.now[0] += 4000.0   # past the hourly retry each time
        h.tick()
        assert h.row("runbook-v2").state == CONFLICT and h.row("runbook-v2").code == "predecessor_timeout"


def test_a_record_hash_asked_for_is_not_asked_again_while_the_revision_is_the_same(h, fake):   # m-new-9
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    real = h.providers["p0"].ingest.list_documents
    h.providers["p0"].ingest.list_documents = lambda **kw: [replace(d, record_sha256=None) for d in real(**kw)]
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    with h.store.lock:
        h.engine.note(["runbook-v1", "runbook-v2"])
    h.tick()
    h.tick()
    def gets():
        return len([c for c in fake.calls() if c[0] == "GET" and c[1].endswith("/runbook-v2")])
    before = gets()
    h.tick()
    h.tick()
    assert gets() == before


def test_an_outbox_made_before_the_sent_list_is_opened_and_read_as_empty(tmp_path):
    import sqlite3

    from synapse.knowledge.sync.outbox import Outbox
    db = sqlite3.connect(tmp_path / "old.db")
    db.executescript("CREATE TABLE retain (doc_id TEXT NOT NULL, provider TEXT NOT NULL, keep INTEGER NOT NULL, PRIMARY KEY (doc_id, provider));"
                     "INSERT INTO retain VALUES ('runbook-v2', 'p0', 1);")
    db.commit()
    db.close()
    box = Outbox(tmp_path / "old.db")
    assert box.modes("p0") == {"runbook-v2": True} and box.sent("p0") == {}
    box.set_sent("runbook-v2", "p0", ("runbook-v1", "runbook-v0"))
    assert box.sent("p0") == {"runbook-v2": ("runbook-v0", "runbook-v1")}


def test_withdrawing_the_current_edition_never_erases_the_retained_one_before_it():
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2"), "runbook-v2": Want("runbook-v2", "delete")}
    p = run([V1_LINKED, held(KEPT)], wants=wants, modes={"runbook-v2": True}, sent={"runbook-v2": ("runbook-v1",)})
    assert not [a for a in p.actions if a.id == "runbook-v1"] and p.conflicts["runbook-v1"] == "retained_orphaned"


def test_a_four_edition_chain_never_erases_a_retained_edition():
    v4 = Doc("runbook-v4", "# Runbook\n\nFourth.\n", ("public",), "2026-10-01", approved_by="ops", supersedes=("runbook-v3",))
    wants = {"runbook-v1": Want("runbook-v1", "delete", superseded_by="runbook-v2"), "runbook-v2": Want("runbook-v2", "delete", superseded_by="runbook-v3"),
             "runbook-v3": Want("runbook-v3", "delete", superseded_by="runbook-v4"), "runbook-v4": Want("runbook-v4", "put", v4)}
    kept = [old(superseded_by="runbook-v2"), RemoteDoc("runbook-v2", 1, "indexed", "i1", superseded_by="runbook-v3"), RemoteDoc("runbook-v3", 1, "indexed", "i1")]
    p = run(kept, wants=wants, modes={"runbook-v4": True})
    assert not [a for a in p.actions if a.id in ("runbook-v1", "runbook-v2") and a.op in ("delete", "unroute")]
    assert p.conflicts.get("runbook-v1") == "retained_orphaned"


def test_a_third_console_edition_leaves_the_first_edition_retained(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])
    for _ in range(3):
        h.tick()
    h.approve("runbook-v3", title="Runbook", body="Drain, check, then restart the worker.")
    h.withdraw("runbook-v2", edition="runbook-v3")
    h.commit(["runbook-v2", "runbook-v3"])
    for _ in range(3):
        h.tick()
    assert "runbook-v1" in fake.docs and "runbook-v1" not in fake.tombstones, [c[1] for c in fake.calls("DELETE")]


def test_a_plain_withdrawal_of_the_current_edition_leaves_the_retained_one(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])
    for _ in range(3):
        h.tick()
    h.withdraw("runbook-v2")
    h.commit(["runbook-v2"])
    for _ in range(3):
        h.tick()
    assert "runbook-v1" not in fake.tombstones, [c[1] for c in fake.calls("DELETE")]


def test_an_unchanged_retained_edition_with_no_stored_list_and_its_old_edition_gone_stays_in_step():
    p = run([held(KEPT)], modes={"runbook-v2": True}, sent={})
    assert not p.actions and set(p.synced) == {"runbook-v2"}


def test_a_synced_retained_edition_with_no_stored_list_gets_it_back(h, fake):
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.commit(["runbook-v1", "runbook-v2"])
    for _ in range(3):
        h.tick()
    assert h.engine.outbox.sent("p0") == {"runbook-v2": ("runbook-v1",)}
    h.engine.outbox.set_sent("runbook-v2", "p0", ())   # an outbox that predates the stored list
    h.tick()
    assert h.engine.outbox.sent("p0") == {"runbook-v2": ("runbook-v1",)}


def test_a_send_path_conflict_stays_a_conflict_after_the_hourly_retry(h):   # R3-m1
    want, act = replace(WANTS["runbook-v2"], doc=KEPT), Action("runbook-v2", "put", 2, "drifted")
    refuse, states = IngestError("invalid", 422, field="supersedes"), []
    for dt in (0, 600, 600, 3600, 60):
        h.now[0] += dt
        states.append(h.engine.sender._failed(h.providers["p0"], want, act, refuse))
    assert states[-1] == "conflict" and states[-2] == "conflict", states


def test_a_predecessor_conflict_is_due_at_once_so_the_put_goes_when_the_old_edition_is_indexed(h, fake):   # R3-m2
    h.approve("runbook-v1", title="Runbook", body="Restart the worker.")
    h.commit(["runbook-v1"])
    h.approve("runbook-v2", title="Runbook", body="Drain, then restart the worker.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    fake.docs["runbook-v1"]["state"] = "pending"
    h.commit(["runbook-v1", "runbook-v2"])
    h.tick()
    h.now[0] += 1000.0
    h.tick()
    assert h.row("runbook-v2").code == "predecessor_timeout"
    fake.docs["runbook-v1"]["state"] = "indexed"
    h.now[0] += 5.0   # far short of the hourly retry
    h.tick()
    h.tick()
    assert h.row("runbook-v2").state == "synced" and fake.docs["runbook-v1"].get("superseded_by") == "runbook-v2"


def test_a_reply_that_is_not_indexed_stores_no_supersedes_list(h):   # R3-m3
    h.outbox.set_mode("runbook-v2", "p0", True)
    want = replace(WANTS["runbook-v2"], doc=KEPT)
    p = h.providers["p0"]
    p.ingest.put = lambda doc, revision=None: SimpleNamespace(status=200, retry_after_s=0.0, doc=RemoteDoc("runbook-v2", 1, "failed", "i2", error_code="schema"))
    assert h.engine.sender._put(p, want, None, "-") == "failed"
    assert h.outbox.sent("p0") == {}


def test_the_record_hash_cache_never_serves_a_stale_index_version(h):   # R3-m4
    p, calls = h.providers["p0"], []
    p.ingest.get = lambda id: calls.append(id) or RemoteDoc(id, 1, "indexed", "i1", "c", "r")
    wants = {"runbook-v2": replace(WANTS["runbook-v2"], doc=KEPT)}
    first = h.engine._with_record_hashes(p, wants, {"runbook-v2": RemoteDoc("runbook-v2", 1, "indexed", "i1")})
    later = h.engine._with_record_hashes(p, wants, {"runbook-v2": RemoteDoc("runbook-v2", 1, "indexed", "i7")})
    assert calls == ["runbook-v2"] and first["runbook-v2"].record_sha256 == later["runbook-v2"].record_sha256 == "r" and later["runbook-v2"].index_version == "i7"
    h.engine._with_record_hashes(p, wants, {})
    assert not h.engine._hashes


def test_two_openers_of_an_old_outbox_do_not_fail_on_the_added_column(tmp_path, monkeypatch):   # R3-m5
    from synapse.knowledge.sync import outbox

    class Blind:   # the first opener's check saw no column; the second added it before this one's ALTER
        def __init__(self, db):
            self._db = db

        def execute(self, sql, *a):
            return iter(()) if "table_info(retain)" in sql else self._db.execute(sql, *a)

        def __getattr__(self, name):
            return getattr(self._db, name)

    db = tmp_path / "o.db"
    outbox.Outbox(db).close()
    real = sqlite3.connect
    monkeypatch.setattr(outbox.sqlite3, "connect", lambda *a, **k: Blind(real(*a, **k)))
    outbox.Outbox(db).close()
