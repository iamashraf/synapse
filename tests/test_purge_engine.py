"""The purge engine against the fake provider: the request, its retries, the proof, a provider that comes back, and the local copies."""
import logging

import pytest
from ingest_fakes import IngestFake, err
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness

from synapse.knowledge.answerlog import AnswerLog, AnswerRecord
from synapse.knowledge.ground.ingest_wire import body_of
from synapse.knowledge.sync.purge import PurgeRefused
from synapse.knowledge.sync.purge_ledger import COMPLETE, FAILED, HOST, VERIFIED
from synapse.knowledge.sync.purge_local import HOLLOW, REMOVED
from synapse.knowledge.sync.purge_run import REAPPEAR_S

BODY = "The runbook step is to restart the queue worker twice."


@pytest.fixture
def fake():
    f = PurgeFake()
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = PurgeHarness(tmp_path, fake)
    x.withdrawn_doc("runbook-v1", body=BODY)
    yield x
    x.close()


def request(h, id="runbook-v1", rid="pr-00000001", reason="retention"):
    return h.purge.request(id, rid, reason, "owner", "aud-1")


def provider_row(h, id="runbook-v1"):
    return next(r for r in h.ledger.rows(doc_id=id) if r.provider != HOST)


def test_a_dry_run_lists_what_would_go_and_changes_nothing(h, fake):
    out = h.purge.dry_run("runbook-v1", "retention")
    assert out["ready"] and out["providers"][0]["artifacts"] == [{"store": "index", "count": 4}, {"store": "text", "count": 1}] and out["manual"] == []
    assert not h.ledger.purged("runbook-v1") and not fake.purged
    assert BODY in (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")


def test_a_purge_hollows_the_file_keeps_the_id_withdrawn_and_the_provider_proves_it(h, fake):
    out = request(h)
    assert out["purged"] and out["providers"][0]["state"] == COMPLETE and out["providers"][0]["stores"]["text"] == "erased"
    text = (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")
    assert body_of(text) == HOLLOW and BODY not in text and "audience: public" in text
    assert h.store.get("runbook-v1")["status"] == "withdrawn" and "runbook-v1" in h.engine.snapshot()
    assert h.engine.withdrawn_ids() == {"runbook-v1"}
    assert fake.purged["runbook-v1"]["request"] == "pr-00000001" and fake.purge_bodies[-1]["approved_by"] == "owner" and fake.purge_bodies[-1]["audit_id"] == "aud-1"
    puts = len(fake.calls("PUT"))
    h.tick()   # the reconciler leaves a purged id alone: no PUT, no error
    assert len(fake.calls("PUT")) == puts and h.ledger.purged("runbook-v1")


def test_the_same_request_id_again_sends_nothing_and_another_id_for_a_purged_document_is_refused(h, fake):
    request(h)
    before = len(fake.purge_bodies)
    assert request(h)["purged"] and len(fake.purge_bodies) == before
    with pytest.raises(PurgeRefused) as e:
        request(h, rid="pr-00000002")
    assert e.value.code == "already_purged"


def test_a_slow_provider_is_verified_then_complete_once_its_stores_are_erased(tmp_path):
    fake = PurgeFake(slow=True)
    h = PurgeHarness(tmp_path, fake)
    h.withdrawn_doc("runbook-v1", body=BODY)
    assert request(h)["providers"][0]["state"] == VERIFIED
    h.purge.tick()
    assert provider_row(h).state == VERIFIED
    fake.advance()
    h.purge.tick()
    row = provider_row(h)
    assert row.state == COMPLETE and set(row.stores.values()) == {"erased"}
    assert [e["result"] for e in h.ledger.events("runbook-v1") if e["provider"] != HOST] == ["requested", "verified", "complete"]
    h.close()
    fake.close()


def test_a_provider_that_is_down_is_retried_with_the_same_id_and_the_others_are_not_held(tmp_path):
    a, b = PurgeFake(), PurgeFake()
    h = PurgeHarness(tmp_path, a, b)
    h.withdrawn_doc("runbook-v1", body=BODY)
    a.fault("POST", "/v1/documents/runbook-v1/purge", err(503, "unavailable"), times=2)
    request(h)
    rows = {r.provider: r for r in h.ledger.rows(doc_id="runbook-v1")}
    assert rows["p0"].state == "pending" and rows["p0"].code == "unavailable" and rows["p1"].state == COMPLETE
    h.purge.tick()   # inside the backoff: nothing is sent
    assert len(a.calls("POST")) == 1
    h.now[0] += 600
    h.purge.tick()
    h.now[0] += 600
    h.purge.tick()
    assert {r.provider: r.state for r in h.ledger.rows(doc_id="runbook-v1")} == {"p0": COMPLETE, "p1": COMPLETE, HOST: COMPLETE}
    assert len(a.calls("POST")) == 3 and {b["purge_request_id"] for b in a.purge_bodies} == {"pr-00000001"}   # two refused, one taken: one request id throughout
    h.close()
    a.close()
    b.close()


def test_a_current_document_and_a_pending_withdrawal_are_refused_and_nothing_changes(h, fake, tmp_path):
    h.approve("live-doc")
    h.commit(["live-doc"])
    with pytest.raises(PurgeRefused) as e:
        request(h, "live-doc")
    assert e.value.code == "current"
    h.approve("late-doc")
    h.commit(["late-doc"])
    fake.fault("DELETE", "/v1/documents/late-doc", err(503, "unavailable"), times=9)
    h.withdraw("late-doc")
    h.commit(["late-doc"])
    with pytest.raises(PurgeRefused) as e:
        request(h, "late-doc")
    assert e.value.code == "withdraw_pending" and not h.ledger.purged("late-doc")
    with pytest.raises(PurgeRefused) as e:
        request(h, "no-such-doc")
    assert e.value.code == "not_found"


def test_a_provider_without_purge_support_is_a_manual_step_and_is_never_sent_a_purge(tmp_path):
    fake = IngestFake()
    h = PurgeHarness(tmp_path, fake)
    h.withdrawn_doc("runbook-v1", body=BODY)
    assert h.purge.dry_run("runbook-v1", "retention")["manual"] == ["p0"]
    out = request(h)
    assert out["purged"] and out["providers"] == [] and out["manual"] == ["p0"]
    assert body_of((h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")) == HOLLOW
    assert not [c for c in fake.log if c[1].endswith("/purge")]
    h.close()
    fake.close()


def test_a_purged_id_that_comes_back_live_is_an_alert_and_a_second_purge_after_the_reconciler_withdraws_it(h, fake, caplog):
    request(h)
    rec = {"revision": 1, "content_sha256": "1" * 64, "record_sha256": fake.purged["runbook-v1"]["sha"], "labels": ["public"]}
    fake.restore_live("runbook-v1", rec)
    h.now[0] += REAPPEAR_S
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        h.purge.tick()
    assert "result=reappeared" in caplog.text and provider_row(h).code == "reappeared"
    h.now[0] += 120
    h.purge.tick()   # the provider calls it current: refused, tried again soon
    assert provider_row(h).state == FAILED and provider_row(h).code == "current_edition"
    h.tick()   # the reconciler withdraws it again (the want is still a delete)
    h.now[0] += 120
    fake.docs.pop("runbook-v1", None)
    fake.tombstones["runbook-v1"] = rec | {"withdrawn_index_version": "v9"}
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and "runbook-v1" in fake.purged
    assert "reappeared" in [e["result"] for e in h.ledger.events("runbook-v1")]


def test_the_ledger_and_its_events_survive_the_sync_event_pruning(h):
    request(h)
    events, _, _ = h.outbox.events_after(0, 100)
    assert h.outbox.ack(events[-1]["seq"])
    h.now[0] += 90 * 86400
    h.engine.housekeeping()
    assert h.outbox.events_after(0, 100)[0] == []   # the sync events are gone
    assert h.ledger.purged("runbook-v1") and h.ledger.events("runbook-v1")


def answer(i, doc, spoken):
    return AnswerRecord(answer_id=f"{i:032x}", call_id="c1", agent="support", question="What is the step?",
                        passages=[{"passage_id": f"{doc}#1", "n": 1, "document": doc, "effective_date": "2026-01-01", "superseded_by": None, "tags": []}],
                        cited=[f"{doc}#1"], spoken=spoken, status="ok", failures=[], checks={"citation": "pass"}, model_calls=1,
                        tokens={"input": 1, "cache_read": 0, "cache_creation": 0, "output": 1}, total_ms=10, created_at="2026-12-20T10:00:00Z")


@pytest.mark.parametrize(("reason", "scrubbed"), [("erasure", True), ("retention", False), ("legal", False), ("mistake", False)])
def test_only_an_erasure_scrubs_the_spoken_text_of_answers_that_cited_the_document(tmp_path, fake, reason, scrubbed):
    log = AnswerLog(tmp_path / "answers.db")
    log.add(answer(1, "runbook-v1", "Restart the queue worker twice."))
    log.add(answer(2, "other-doc", "Something else."))
    h = PurgeHarness(tmp_path, fake, answers=log)
    h.withdrawn_doc("runbook-v1", body=BODY)
    assert h.purge.dry_run("runbook-v1", reason)["host"] == {"files": 1, "answers": 1, "scrubbed_answers": scrubbed}
    request(h, reason=reason)
    spoken = {a: log.get(a)["spoken"] for a in (f"{1:032x}", f"{2:032x}")}
    assert (spoken[f"{1:032x}"] == REMOVED) is scrubbed and spoken[f"{2:032x}"] == "Something else."
    assert log.get(f"{1:032x}")["passages"][0]["document"] == "runbook-v1"   # the citation row stays
    h.close()


def test_a_provider_at_its_tombstone_bound_fails_the_row_and_alerts_never_silently(tmp_path, caplog):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.withdrawn_doc("runbook-v1", body=BODY)
    h.now[0] += 1
    fake.tombstones.pop("runbook-v1")   # the provider never saw it: the purge needs a new tombstone
    fake.max_tombstones = 0
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        request(h)
    row = provider_row(h)
    assert row.state == FAILED and row.code == "too_large" and "result=too_large" in caplog.text
    h.close()
    fake.close()
