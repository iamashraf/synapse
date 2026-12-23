"""The purge ledger and the engine's bookkeeping: one purge per document, the host copies that a crash leaves, a pass that cannot overlap another, the hash of an erased
text, the file's mode, and a request id that cannot be reused for another body."""
import logging
import os
import stat

import pytest
from ingest_fakes import err
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness

from synapse.knowledge.answerlog import AnswerLog, AnswerRecord
from synapse.knowledge.sync import purge as purge_module
from synapse.knowledge.sync.purge import PurgeEngine, PurgeRefused
from synapse.knowledge.sync.purge_ledger import (
    ADDED,
    COMPLETE,
    DOC_PURGED,
    HOST,
    KNOWN,
    PENDING,
    VERIFIED,
    PurgeLedger,
)
from synapse.knowledge.sync.purge_local import HOLLOW, REMOVED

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


def request(h, id="runbook-v1", rid="pr-00000001", reason="retention", by="owner", audit="aud-1"):
    return h.purge.request(id, rid, reason, by, audit)


def host_row(h):
    return next(r for r in h.ledger.rows(doc_id="runbook-v1") if r.provider == HOST)


def provider_row(h):
    return next(r for r in h.ledger.rows(doc_id="runbook-v1") if r.provider != HOST)


def test_two_request_ids_for_one_document_write_one_set_of_rows(h):
    targets = {"p0": ("a" * 64, PENDING, "")}
    assert h.ledger.add("runbook-v1", "pr-00000001", "retention", "o", "a", targets) == ADDED
    assert h.ledger.add("runbook-v1", "pr-00000002", "retention", "o", "a", targets) == DOC_PURGED
    assert h.ledger.add("runbook-v1", "pr-00000001", "retention", "o", "a", targets) == KNOWN
    assert {r.purge_request_id for r in h.ledger.rows(doc_id="runbook-v1")} == {"pr-00000001"}


def test_the_second_of_two_requests_that_both_passed_the_checks_is_refused_and_hollows_nothing_twice(h, monkeypatch):
    first = request(h)
    monkeypatch.setattr(h.ledger, "purged", lambda doc_id: False)   # both requests saw "not purged yet": the race
    with pytest.raises(PurgeRefused) as e:
        request(h, rid="pr-00000002")
    assert e.value.code == "already_purged" and first["purge_request_id"] == "pr-00000001"
    assert {r.purge_request_id for r in h.ledger.rows(doc_id="runbook-v1")} == {"pr-00000001"}


def test_a_crash_between_the_ledger_and_the_hollow_leaves_the_host_row_pending_and_the_next_pass_finishes_it(h, monkeypatch, caplog):
    def boom(store, doc_id):
        raise OSError("disk")
    monkeypatch.setattr(purge_module, "hollow", boom)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        out = request(h)
    assert out["purged"] and host_row(h).state == PENDING and "host copies failed" in caplog.text
    assert BODY in (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")
    monkeypatch.undo()
    h.purge.tick()
    assert host_row(h).state == COMPLETE and BODY not in (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")


def answer(spoken):
    return AnswerRecord(answer_id=f"{1:032x}", call_id="c1", agent="support", question="What is the step?",
                        passages=[{"passage_id": "runbook-v1#1", "n": 1, "document": "runbook-v1", "effective_date": "2026-01-01", "superseded_by": None, "tags": []}],
                        cited=["runbook-v1#1"], spoken=spoken, status="ok", failures=[], checks={"citation": "pass"}, model_calls=1,
                        tokens={"input": 1, "cache_read": 0, "cache_creation": 0, "output": 1}, total_ms=10, created_at="2026-12-20T10:00:00Z")


def test_a_crash_between_the_hollow_and_the_scrub_of_an_erasure_is_finished_by_the_next_pass(tmp_path, fake, monkeypatch):
    log = AnswerLog(tmp_path / "answers.db")
    log.add(answer("Restart the queue worker twice."))
    h = PurgeHarness(tmp_path, fake, answers=log)
    h.withdrawn_doc("runbook-v1", body=BODY)
    calls = []

    def boom(answers, doc_id):
        calls.append(doc_id)
        raise IndexError("row")
    monkeypatch.setattr(purge_module, "scrub_answers", boom)
    request(h, reason="erasure")
    assert host_row(h).state == PENDING and log.get(f"{1:032x}")["spoken"] != REMOVED
    monkeypatch.undo()
    h.purge.tick()
    assert host_row(h).state == COMPLETE and log.get(f"{1:032x}")["spoken"] == REMOVED and calls
    h.close()


def test_a_restart_finishes_the_host_copies_even_when_no_provider_can_be_sent_a_purge(h, tmp_path):
    ledger = PurgeLedger(tmp_path / "sync" / "purge.db")   # where PurgeEngine.open looks
    ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {})
    ledger.close()
    engine = PurgeEngine.open(h.store, h.engine, {})
    assert next(r for r in engine.ledger.rows() if r.provider == HOST).state == COMPLETE and BODY not in (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8")
    assert (h.store.withdrawn / "runbook-v1.md").read_text(encoding="utf-8").endswith(HOLLOW)
    engine.close()


def test_a_pass_that_finds_another_running_does_nothing(h, fake):
    h.purge._tick_lock.acquire()
    before = len(fake.log)
    h.purge.tick()
    assert len(fake.log) == before
    h.purge._tick_lock.release()


def test_an_update_from_a_stale_read_is_refused_and_writes_no_event(h):
    request(h)
    row = provider_row(h)
    events = len(h.ledger.events("runbook-v1"))
    assert h.ledger.update(row, VERIFIED, "", next_at=5.0) and not h.ledger.update(row, PENDING, "late", next_at=9.0)
    assert provider_row(h).state == VERIFIED and provider_row(h).next_at == 5.0 and len(h.ledger.events("runbook-v1")) == events + 1


def test_attempts_start_again_when_the_state_moves(h, fake):
    fake.fault("POST", "/v1/documents/runbook-v1/purge", err(503, "unavailable"), times=3)
    request(h)
    for _ in range(2):
        h.now[0] += 600
        h.purge.tick()
    assert provider_row(h).state == PENDING and provider_row(h).attempts == 3
    h.now[0] += 600
    h.purge.tick()
    assert provider_row(h).state == COMPLETE and provider_row(h).attempts == 0


def test_an_erasure_keeps_no_record_hash_once_the_provider_has_stopped_serving_and_the_event_says_so(tmp_path, fake):
    h = PurgeHarness(tmp_path, fake)
    h.withdrawn_doc("runbook-v1", body=BODY)
    sha = fake.tombstones["runbook-v1"]["record_sha256"]
    request(h, reason="erasure")
    assert provider_row(h).expected_sha == "" and "sha_cleared" in [e["result"] for e in h.ledger.events("runbook-v1")]
    assert fake.purge_bodies[0]["expected_record_sha256"] == sha and sha not in str([vars(r) for r in h.ledger.rows()])
    h.close()


def test_a_retention_purge_keeps_its_hash_for_the_audit(h, fake):
    request(h)
    assert provider_row(h).expected_sha == fake.tombstones["runbook-v1"]["record_sha256"]


def test_the_same_request_id_with_another_body_is_refused_and_the_same_body_is_not(h, fake):
    request(h)
    for change in ({"reason": "legal"}, {"by": "someone"}, {"audit": "aud-2"}):
        with pytest.raises(PurgeRefused) as e:
            request(h, **change)
        assert e.value.code == "request_id_used"
    assert request(h)["purged"] and len(fake.purge_bodies) == 1 and host_row(h).reason == "retention"


def test_the_ledger_file_and_its_wal_are_owner_only_even_when_it_existed_with_looser_rights(tmp_path):
    path = tmp_path / "sync" / "purge.db"
    path.parent.mkdir()
    path.write_text("")
    path.chmod(0o644)
    ledger = PurgeLedger(path)
    ledger.add("doc-a", "pr-00000001", "retention", "o", "a", {})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert all(stat.S_IMODE(os.stat(f"{path}{s}").st_mode) == 0o600 for s in ("-wal", "-shm") if os.path.exists(f"{path}{s}"))
    ledger.close()


def test_closing_waits_for_the_pass_in_flight_and_closes_the_clients(h, fake):
    request(h)
    h.purge.close()
    h.purge.tick()   # a pass after close does nothing and does not touch the closed ledger
    assert h.clients["p0"]._http._http.is_closed
