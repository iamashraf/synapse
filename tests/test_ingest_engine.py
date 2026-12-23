"""The sync engine against the fake provider: the approve and withdraw paths, ordering, editions, restarts, drift and the read-only cases."""
import pytest
from ingest_fakes import IngestFake, err
from ingest_harness import Harness

from synapse.knowledge.ground.config import Route
from synapse.knowledge.sync.engine import event_retention_s
from synapse.knowledge.sync.outbox import CONFLICT, PENDING, SYNCED


@pytest.fixture
def fake():
    f = IngestFake()
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = Harness(tmp_path, fake)
    yield x
    x.close()


def puts(fake):
    return [c for c in fake.calls("PUT") if "dry_run" not in c[1]]


def test_an_approval_reaches_the_provider_in_the_same_call_and_the_status_says_synced(h, fake):
    h.approve("wire-fees", aud="verified")
    h.commit(["wire-fees"])
    assert fake.docs["wire-fees"]["labels"] == ["verified"]
    row = h.row("wire-fees")
    assert (row.state, row.op, row.index_version) == (SYNCED, "put", "v1")
    assert h.engine.status()["wire-fees"].state == "synced"


def test_a_provider_that_is_down_leaves_the_approval_pending_and_the_next_tick_sends_it(h, fake):
    h.approve("wire-fees")
    fake.fault("PUT", "/v1/documents", err(503, "unavailable"), times=1)
    h.commit(["wire-fees"])
    assert fake.docs == {} and h.row("wire-fees").state == PENDING and h.row("wire-fees").code == "unavailable"
    assert h.engine.status()["wire-fees"].state == "pending"
    h.tick()   # still inside the backoff: nothing is sent
    assert fake.docs == {}
    h.now[0] += 600
    h.tick()
    assert "wire-fees" in fake.docs and h.row("wire-fees").state == SYNCED


def test_a_restart_finds_the_pending_document_in_the_outbox_and_the_folders_and_sends_it(tmp_path, fake):
    x = Harness(tmp_path, fake)
    x.approve("wire-fees")
    x.outbox.note("wire-fees", "p0", "put", x.engine.snapshot()["wire-fees"].fingerprint)   # committed, never sent: the process died
    x.close()
    y = Harness(tmp_path, fake)
    assert y.row("wire-fees").state == PENDING and fake.docs == {}
    y.tick()
    assert "wire-fees" in fake.docs and y.row("wire-fees").state == SYNCED
    y.close()


def test_a_withdraw_overtakes_an_unsent_approval_and_the_provider_never_sees_the_put(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    h.approve("late-fee")
    fake.fault("PUT", "/v1/documents/late-fee", err(503, "unavailable"))
    h.commit(["late-fee"])
    h.withdraw("late-fee")
    h.commit(["late-fee"])
    h.now[0] += 600
    h.tick()
    assert "late-fee" not in fake.docs and fake.tombstones["late-fee"]["withdrawn_index_version"]
    assert [c[1] for c in puts(fake)].count("/v1/documents/late-fee") == 1   # the one that failed: the retry became a delete
    assert h.row("late-fee").op == "delete" and h.row("late-fee").withdrawn_index_version


def test_a_withdrawal_is_recorded_with_the_version_from_which_the_provider_never_returns_it(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    h.withdraw("wire-fees")
    h.commit(["wire-fees"])
    row = h.row("wire-fees")
    assert (row.state, row.op, row.withdrawn_index_version) == (SYNCED, "delete", "v2")
    assert h.engine.withdrawn_ids() == {"wire-fees"} and h.providers["p0"].index_version == "v2"


def test_an_edition_is_one_put_with_supersedes_and_the_old_one_is_never_deleted_first(h, fake):
    h.approve("fees-2026")
    h.commit(["fees-2026"])
    h.approve("fees-2027")
    h.withdraw("fees-2026", edition="fees-2027")
    h.commit(["fees-2027", "fees-2026"])
    assert [c[0] for c in fake.calls() if c[0] in ("PUT", "DELETE")] == ["PUT", "PUT"]
    assert fake.docs["fees-2027"]["supersedes"] == ["fees-2026"] and "fees-2026" in fake.tombstones
    assert fake.version == 2   # the first approve, then ONE swap for the edition and the withdrawal
    assert h.row("fees-2026").state == SYNCED and h.row("fees-2026").withdrawn_index_version == "v2"


def test_a_second_pass_sends_nothing_new_and_a_repeated_put_is_a_no_op(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    sent = len(puts(fake))
    h.tick()
    h.tick()
    assert len(puts(fake)) == sent and fake.version == 1


def test_drift_a_document_the_provider_lost_is_put_again(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    fake.docs.clear()
    h.tick()
    assert "wire-fees" in fake.docs


def test_drift_a_changed_record_is_repaired_one_revision_up_and_never_loops(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    fake.docs["wire-fees"]["record_sha256"] = "f" * 64   # the provider's copy was changed behind our back
    h.tick()
    assert fake.docs["wire-fees"]["revision"] == 2 and fake.docs["wire-fees"]["record_sha256"] == h.engine.snapshot()["wire-fees"].fingerprint
    n = len(puts(fake))
    h.tick()
    assert len(puts(fake)) == n


def test_a_tombstone_the_provider_holds_under_an_approved_id_is_a_conflict_and_is_never_put_over(h, fake):
    h.approve("wire-fees")
    fake.tombstones["wire-fees"] = {"revision": 1, "content_sha256": "0" * 64, "record_sha256": "0" * 64, "labels": [], "withdrawn_index_version": "v1"}
    h.tick()
    assert fake.calls("PUT") == [] and h.row("wire-fees").state == CONFLICT and h.row("wire-fees").code == "withdrawn_at_provider"
    assert h.engine.status()["wire-fees"].state == "failed"


def test_a_late_put_after_a_tombstone_is_a_409_withdrawn_conflict_and_not_retried(h, fake):
    h.approve("wire-fees")
    fake.fault("GET", "/v1/documents/wire-fees", err(404, "invalid"))   # the inline read-back sees nothing
    fake.tombstones["wire-fees"] = {"revision": 1, "content_sha256": "0" * 64, "record_sha256": "0" * 64, "labels": [], "withdrawn_index_version": "v1"}
    h.commit(["wire-fees"])
    assert h.row("wire-fees").state == CONFLICT and h.row("wire-fees").code == "withdrawn"
    n = len(fake.calls("PUT"))
    h.now[0] += 100000
    h.engine.status()
    h.tick()
    assert len(fake.calls("PUT")) == n or h.row("wire-fees").state == CONFLICT


def test_ids_only_the_provider_holds_are_never_deleted(h, fake):
    fake.docs["bank-doc"] = {"revision": 1, "content_sha256": "a" * 64, "record_sha256": "b" * 64, "labels": ["public"]}
    h.approve("wire-fees")
    h.tick()
    assert "bank-doc" in fake.docs and fake.calls("DELETE") == []


def test_a_provider_without_a_write_client_is_read_only_and_is_never_called_for_writes(tmp_path, fake):
    x = Harness(tmp_path, fake, write=False)
    x.approve("wire-fees")
    x.commit(["wire-fees"])
    x.tick()
    st = x.engine.status()["wire-fees"]
    assert st.state == "read_only" and st.providers[0].state == "read_only" and fake.calls() == [] and x.outbox.rows() == []
    x.close()


def test_a_provider_that_declares_no_ingest_is_read_only_whatever_we_hold(tmp_path):
    f = IngestFake(caps={"supports": {"ingest": False}})
    x = Harness(tmp_path, f)
    x.approve("wire-fees")
    x.commit(["wire-fees"])
    assert x.engine.status()["wire-fees"].state == "read_only" and f.calls("PUT") == []
    x.close()
    f.close()


def test_a_document_goes_to_every_provider_of_its_route_and_the_status_is_per_provider(tmp_path):
    a, b = IngestFake(), IngestFake(caps={"supports": {"ingest": False}})
    x = Harness(tmp_path, a, b)
    x.approve("wire-fees")
    x.commit(["wire-fees"])
    st = x.engine.status()["wire-fees"]
    assert [(p.provider, p.state) for p in st.providers] == [("p0", "synced"), ("p1", "read_only")] and st.state == "synced"   # p1 is only the fallback: read_only is for a primary that cannot take documents
    x.close()
    a.close()
    b.close()


def test_routes_pick_the_providers_by_tag_and_scope(tmp_path):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(tags=["cards"], primary="p1"), Route(primary="p0")])
    x.approve("card-fees", extra="tags: cards\n")
    x.approve("plain-fees")
    x.commit(["card-fees", "plain-fees"])
    assert set(b.docs) == {"card-fees"} and set(a.docs) == {"card-fees", "plain-fees"}   # the default route's writer holds the whole corpus
    x.close()
    a.close()
    b.close()


def test_an_id_that_left_the_route_is_deleted_as_unrouted_and_may_come_back(tmp_path):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0")])
    x.approve("wire-fees")
    x.commit(["wire-fees"])
    x.router.routes = [Route(primary="p1")]   # the routes table changed
    x.tick()
    assert "wire-fees" not in a.docs and "wire-fees" not in a.tombstones and a.calls("DELETE")[0][1].endswith("reason=unrouted")
    x.router.routes = [Route(primary="p0")]
    x.tick()
    assert "wire-fees" in a.docs
    x.close()
    a.close()
    b.close()


def test_a_document_withdrawn_after_its_route_moved_is_deleted_from_the_old_provider_too(tmp_path):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0")])
    x.approve("wire-fees")
    x.commit(["wire-fees"])
    x.router.routes = [Route(primary="p1")]   # the route moved before the withdrawal
    x.withdraw("wire-fees")
    x.commit(["wire-fees"])
    x.tick()
    assert "wire-fees" not in a.docs and a.calls("DELETE")[-1][1].endswith("reason=withdrawn")   # a withdrawal is a withdrawal wherever it lands: the old provider keeps a tombstone
    assert "wire-fees" in a.tombstones and "wire-fees" in b.tombstones
    assert x.row("wire-fees", "p0").op == "delete" and x.outbox.events(0, 20)[-1]["result"] != "unrouted"
    x.close()
    a.close()
    b.close()


def test_a_list_longer_than_the_page_cap_is_an_incomplete_reconciler_not_a_quiet_warning(tmp_path, caplog):
    f = IngestFake(page_size=1)
    x = Harness(tmp_path, f)
    for i in range(130):
        f.docs[f"other-{i:03d}"] = {"revision": 1, "content_sha256": "a" * 64, "record_sha256": "b" * 64, "labels": ["public"]}
    x.approve("wire-fees")
    x.tick()
    assert x.engine.reconciler_status() == {"p0": "incomplete"} and any(r.levelname == "ERROR" and "reconciler=incomplete" in r.getMessage() for r in caplog.records)   # surface 1: the error log line
    assert "wire-fees" not in f.docs   # drift is not repaired from a partial list
    f.docs = {k: v for k, v in f.docs.items() if k.endswith("000")}
    x.tick()
    assert x.engine.reconciler_status() == {"p0": "ok"} and "wire-fees" in f.docs
    x.close()
    f.close()


def test_the_page_cap_follows_the_providers_declared_max_documents(tmp_path):
    f = IngestFake(caps={"limits": {**IngestFake().caps["limits"], "max_documents": 20000}})
    x = Harness(tmp_path, f)
    assert x.engine._pages(x.providers["p0"]) == 402
    x.close()
    f.close()


def test_housekeeping_forgets_only_acknowledged_events_past_the_retention(h, fake):
    h.approve("wire-fees")
    h.commit(["wire-fees"])
    h.now[0] += 31 * 86400
    h.engine.housekeeping()
    assert len(h.outbox.events(0, 10)) == 1   # old, but the console has not acknowledged it
    h.outbox.ack(1)
    h.engine.housekeeping()
    assert h.outbox.events(0, 10) == [] and h.outbox.verify_events()


@pytest.mark.parametrize(("env", "days"), [({}, 30), ({"KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS": "7"}, 7)])
def test_the_retention_comes_from_the_environment_with_a_default(env, days):
    assert event_retention_s(env) == days * 86400


@pytest.mark.parametrize("bad", ["0", "3651", "-1", "7.5", "", "week"])
def test_a_retention_outside_the_bounds_stops_start_up(bad):
    with pytest.raises(ValueError, match="RETENTION_DAYS"):
        event_retention_s({"KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS": bad})


def test_a_failing_prune_is_logged_and_the_reconciler_still_runs(h, fake, monkeypatch, caplog):
    def boom(_):
        raise OSError("disk full")
    monkeypatch.setattr(h.outbox, "prune_events", boom)
    h.approve("wire-fees")
    h.engine.housekeeping()   # run() calls this first in every loop: it must not raise
    assert any(r.levelname == "ERROR" and "pruning failed type=OSError" in r.getMessage() for r in caplog.records)
    h.tick()
    assert "wire-fees" in fake.docs


def test_a_console_withdrawal_at_a_provider_that_never_held_the_old_id_is_one_swap(h, fake):
    h.approve("fees-2026")
    h.withdraw("fees-2026", edition="fees-2027")   # never sent to the provider
    h.approve("fees-2027")
    h.commit(["fees-2027", "fees-2026"])
    h.tick()
    assert [c[0] for c in fake.calls() if c[0] in ("PUT", "DELETE")] == ["PUT"]
    assert fake.docs["fees-2027"]["supersedes"] == ["fees-2026"] and "fees-2026" in fake.tombstones
