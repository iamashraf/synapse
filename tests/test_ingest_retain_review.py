
"""Review fixes for the contract v0.4 retain sync: history is never erased by a route change, a capabilities change or a shortened list. Neutral content."""
import asyncio
import copy
import json
from dataclasses import replace

import pytest
from ingest_fakes import IngestFake
from ingest_harness import Harness
from test_ingest_retain import KEPT, PLAIN, V2, WANTS, held, old

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import Doc
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.outbox import CONFLICT, PENDING
from synapse.knowledge.sync.plan import Action, plan

V1_LINKED = old(superseded_by="runbook-v2")
RETAIN = {"supports": {"ingest": True, "ingest_async": False, "include_superseded": True, "supersedes_mode": "retain"}}


def run(remote, retain=True, routed=None, modes=None, wants=None):
    w = wants or dict(WANTS)
    return plan(w, set(w) if routed is None else routed, {r.id: r for r in remote}, retain, modes)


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
    p = run([V1_LINKED, held(KEPT)], retain=False, modes={"runbook-v2": True})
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
    p = run([held(sent)], wants={"runbook-v3": Want("runbook-v3", "put", V3)}, modes={"runbook-v3": True})
    assert not p.actions and set(p.synced) == {"runbook-v3"}


def test_a_list_is_never_sent_empty_over_a_record_that_kept_history():
    sent = replace(V3, supersedes=("runbook-v1",), keep_superseded=True)
    p = run([held(sent), old()], wants={"runbook-v3": Want("runbook-v3", "put", V3)}, modes={"runbook-v3": True})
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
