"""The round 2 review fixes of the purge engine: what is served right after a request, answers logged before doc_id was kept, a busy checkpoint, the wire stamps,
the hash an unread row reads, a closed engine, a record that is live again, and the wiring the service makes. Neutral content (a runbook)."""
import logging
import random
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from ingest_fakes import Reply, err
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness
from test_ingest_retain_engine import RETAIN, edition
from test_knowledge_documents import READ, TOKEN, State
from test_purge_local import DOC, NOTE, SPOKEN, TITLE, record
from test_past_period import RETAIN as PAST_RETAIN
from test_past_period import V2, as_of, fakes, router, run, store  # noqa: F401

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.purge_wire import Receipt, WireError, utc_stamp
from synapse.knowledge.sync.outbox import CONFLICT
from synapse.knowledge.sync.purge import PurgeRefused
from synapse.knowledge.sync.purge_ledger import COMPLETE, FAILED, HOST, PENDING, VERIFIED
from synapse.knowledge.sync.purge_local import REMOVED, count_answers
from synapse.knowledge.sync.purge_run import (
    RECHECK_S,
    REAPPEAR_S,
    UNSEEN_SHA,
    VERIFIED_POLL_S,
    read_sha,
    supports_purge,
)
from synapse.redteam.ground_fakes import count_words

BODY = "The runbook step is to restart the queue worker twice."
URL = "/v1/documents/runbook-v1"
PURGE_RETAIN = {"supports": {**RETAIN["supports"], "purge": True}}


def make(tmp_path, *fakes, answers=None, title="Fees"):
    h = PurgeHarness(tmp_path, *fakes, answers=answers)
    h.approve("runbook-v1", title=title, body=BODY)
    h.commit(["runbook-v1"])
    h.withdraw("runbook-v1")
    h.commit(["runbook-v1"])
    return h


def request(h, reason="retention", rid="pr-00000001"):
    return h.purge.request("runbook-v1", rid, reason, "owner", "aud-1")


def prow(h, name="p0"):
    return next(r for r in h.ledger.rows(doc_id="runbook-v1") if r.provider == name)


def events(h, name="p0"):
    return [e["result"] for e in h.ledger.events("runbook-v1") if e["provider"] == name]


# retain N1: the screen after a request

def test_a_purged_replaced_edition_is_screened_out_right_after_the_request_not_at_the_next_snapshot(tmp_path):
    from synapse.knowledge.editions import EditionTable
    from synapse.knowledge.passages import Passage
    from synapse.knowledge.result import SearchResult
    fake = PurgeFake(caps=PURGE_RETAIN)
    h = PurgeHarness(tmp_path, fake)
    h.store.is_purged = h.ledger.purged
    edition(h)
    h.tick()
    h.router.withdrawn = h.engine.withdrawn_ids
    h.router.superseded = EditionTable(h.store).superseded_ids
    old = Passage("fake:runbook-v1", "runbook-v1", "Runbook", "Runbook", "public", "Restart the worker.", "runbook-v2", "2026-01-01")
    res = SearchResult("ok", 0.9, [(old, 0.9)])
    with pytest.raises(Unavailable):
        h.router._screen(h.providers["p0"], res, past=False)
    h.purge.request("runbook-v1", "pr-00000001", "retention", "owner", "aud-1")
    for past in (False, True):
        with pytest.raises(Unavailable):
            h.router._screen(h.providers["p0"], res, past=past)
    h.close()
    fake.close()


# console N1: answers logged before doc_id was kept name the document by its title

@pytest.fixture
def log(tmp_path):
    return AnswerLog(tmp_path / "answers.db")


def test_an_erasure_scrubs_and_the_dry_run_counts_an_answer_logged_with_the_title_and_no_doc_id(tmp_path, log):
    fake = PurgeFake()
    log.add(record(1, doc=None, title=TITLE))   # before this branch: document = the title, no doc_id
    log.add(record(2, doc="other-doc", title=TITLE))   # a newer record of another document that shares the title: never touched
    h = make(tmp_path, fake, answers=log, title=TITLE)
    assert h.purge.dry_run("runbook-v1", "erasure")["host"]["answers"] == 1
    request(h, "erasure")
    assert log.get(f"{1:032x}")["spoken"] == REMOVED and log.get(f"{1:032x}")["passages"][0]["document"] == "runbook-v1"
    assert log.get(f"{2:032x}")["spoken"] == SPOKEN
    h.close()
    fake.close()


def test_a_legacy_answer_with_a_title_that_json_escapes_is_found(log):
    log.add(record(1, doc=None, title='Réponse "rapide"'))
    assert count_answers(log, DOC, 'Réponse "rapide"') == 1 and count_answers(log, DOC) == 0


# eng N2: a busy checkpoint is not a finished scrub

def test_an_answers_scrub_with_a_reader_open_is_not_complete_and_the_next_pass_finishes_it(tmp_path, log):
    fake = PurgeFake()
    log.add(record(1))
    log.review(f"{1:032x}", "incorrect", "reviewer", NOTE)
    h = make(tmp_path, fake, answers=log)
    reader = sqlite3.connect(log.path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM answers").fetchall()   # a slow answers page mid-read
    request(h, "erasure")
    assert prow(h, HOST).state == PENDING
    reader.execute("COMMIT")
    reader.close()
    with h.purge._tick_lock:   # the inline attempt still waits on the busy log: let it end
        pass
    h.purge.tick()
    assert prow(h, HOST).state == COMPLETE
    wal = Path(f"{log.path}-wal")
    left = log.path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
    assert b"queue worker" not in left.lower()
    h.close()
    fake.close()


def test_a_busy_checkpoint_of_the_purge_ledger_is_raised_and_retried_at_the_next_read_back(tmp_path, caplog):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    h.ledger._db.execute("PRAGMA busy_timeout=0")
    sha = fake.tombstones["runbook-v1"]["record_sha256"]
    reader = sqlite3.connect(tmp_path / "data" / "purge.db", isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM purges").fetchall()
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        request(h, "erasure")
    assert prow(h).expected_sha == "" and "pass failed" in caplog.text   # the hash may still be in the log: the pass says so and does not call it done
    reader.execute("COMMIT")
    reader.close()
    h.now[0] += REAPPEAR_S + 1
    h.purge.tick()
    for name in ("purge.db", "purge.db-wal"):
        path = tmp_path / "data" / name
        assert not path.exists() or sha.encode() not in path.read_bytes()
    h.close()
    fake.close()


# eng N1: the hash an unread row reads is stored before the POST

def test_an_unread_hashless_row_notes_sha_unchecked_once_not_on_every_retry(tmp_path):
    fake = PurgeFake(hashless=True)
    h = make(tmp_path, fake)
    fake.fault("GET", URL, err(503, "unavailable"), times=1)
    fake.fault("POST", URL + "/purge", err(503, "unavailable"), times=4)
    request(h)
    for _ in range(5):
        h.now[0] += 600
        h.purge.tick()
    assert prow(h).state == COMPLETE and events(h).count("sha_unchecked") == 1
    h.close()
    fake.close()


# eng N3, N7: the stamp

@pytest.mark.parametrize(("sent", "kept"), [("2026-12-23T10:00:00.123456789Z", "2026-12-23T10:00:00.123456Z"), ("2026-12-23T10:00:00.5Z", "2026-12-23T10:00:00.500000Z"),
                                            ("2026-12-23t10:00:00z", "2026-12-23T10:00:00Z")])
def test_a_stamp_is_stored_as_formatted_from_the_parsed_time(sent, kept):
    assert utc_stamp(sent) == kept


@pytest.mark.parametrize("bad", ["2026-12-23T24:00:00Z", "2026-12-23T23:59:60Z", "2026-02-30T10:00:00Z", "2026-12-23T10:00:00.1234567890Z"])
def test_a_stamp_with_hour_24_or_a_leap_second_or_a_long_fraction_is_refused(bad):
    with pytest.raises(WireError):
        utc_stamp(bad)


# eng N4: a stamp that is not UTC breaks the contract: loud and once, not a quiet retry for ever

def test_a_provider_that_sends_a_stamp_with_an_offset_is_an_error_once_per_row_and_the_row_stays_pending(tmp_path, caplog):
    fake = PurgeFake(stamp="foreign")
    h = make(tmp_path, fake)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        request(h)
        for _ in range(3):
            h.now[0] += 600
            h.purge.tick()
    assert prow(h).state == PENDING and events(h).count("bad_reply") == 1
    assert len([r for r in caplog.records if "result=bad_reply" in r.getMessage()]) == 1
    h.close()
    fake.close()


# eng N5: a refusal of our own request is an error, not a quiet retry

def test_a_refusal_of_the_whole_request_is_logged_as_an_error(tmp_path, caplog):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("POST", URL + "/purge", err(405, "nope"), times=1)
    with caplog.at_level(logging.ERROR, logger="synapse.knowledge.sync"):
        request(h)
    assert any(r.levelno == logging.ERROR and "code=http_405" in r.getMessage() for r in caplog.records)
    h.close()
    fake.close()


# eng N8: a request in flight at shutdown

def test_the_inline_attempt_after_close_is_skipped_not_a_runtime_error(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    h.purge.close()
    h.purge.attempt()
    h.close()
    fake.close()


# eng N9: the re-read path holds the same guard as the request

def test_an_unread_row_whose_id_is_live_again_is_not_sent_a_purge_and_waits_for_the_withdraw(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("GET", URL, err(503, "unavailable"), times=2)
    request(h)
    assert prow(h).expected_sha == "" and not fake.purge_bodies
    fake.restore_live("runbook-v1", {"revision": 1, "content_sha256": "1" * 64, "record_sha256": "b" * 64, "labels": ["public"]})
    h.now[0] += 600
    h.purge.tick()
    row = prow(h)
    assert not fake.purge_bodies and row.code == "current_edition" and row.next_at == h.now[0] + RECHECK_S
    h.close()
    fake.close()


# eng N6: an erasure row written with its hash by the old layout is cleared at the next read-back

def test_an_old_erasure_row_with_its_hash_is_cleared_on_read_back(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    request(h, "erasure")
    sha = fake.purged["runbook-v1"]["sha"]
    h.ledger._db.execute("UPDATE purges SET expected_sha=? WHERE provider='p0'", (sha,))
    h.now[0] += REAPPEAR_S + 1
    h.purge.tick()
    assert prow(h).state == COMPLETE and prow(h).expected_sha == ""
    h.close()
    fake.close()


# retain N2: a past ask whose only edition in the period is purged

def test_a_past_ask_whose_only_edition_in_the_period_is_purged_is_no_edition_not_a_retry(store, fakes):  # noqa: F811
    store.is_purged = lambda i: i == "runbook-v1"
    r = router(store, ("a", fakes(PAST_RETAIN, [V2])))
    r.withdrawn = lambda: frozenset({"runbook-v1"})
    with pytest.raises(Unavailable) as e:
        run(r.search(as_of(date(2025, 6, 1)), 3.0))
    assert e.value.reason == "no_edition_in_range"


# retain N3: a conflict is for a person, not a wait

def test_a_replaced_edition_whose_sync_is_a_conflict_is_refused_as_sync_conflict_not_supersede_pending(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.approve("runbook-v1", body=BODY)
    h.commit(["runbook-v1"])
    h.withdraw("runbook-v1", edition="runbook-v2")
    row = h.row("runbook-v1")
    h.outbox.failed("runbook-v1", "p0", row.op, row.fingerprint, "retain_unsupported", 0.0, conflict=True)
    assert h.row("runbook-v1").state == CONFLICT
    with pytest.raises(PurgeRefused) as e:
        request(h)
    assert e.value.code == "sync_conflict" and not h.ledger.purged("runbook-v1")
    h.close()
    fake.close()


# retain N4: zeros only for no record or a withdrawn one

def test_the_zero_hash_is_only_for_no_record_or_a_withdrawn_one():
    withdrawn = RemoteDoc("x", 1, "withdrawn", "v1")
    assert read_sha(None) == (UNSEEN_SHA, "") and read_sha(withdrawn) == (UNSEEN_SHA, "sha_unchecked")
    assert read_sha(RemoteDoc("x", 1, "withdrawn", "v1", record_sha256="a" * 64)) == ("a" * 64, "")
    with pytest.raises(IngestError) as e:
        read_sha(RemoteDoc("x", 1, "indexed", "v1", superseded_by="y"))
    assert e.value.code == "no_record_hash"


def test_a_retained_edition_whose_provider_shows_no_hash_is_refused_not_sent_zeros(tmp_path):
    fake = PurgeFake(caps=PURGE_RETAIN)
    h = PurgeHarness(tmp_path, fake)
    edition(h)
    h.tick()
    fake.hashless = "all"   # after the sync: the provider's own GET of the kept edition now shows no hash
    with pytest.raises(PurgeRefused) as e:
        request(h)
    assert e.value.code == "no_record_hash" and not fake.purge_bodies
    h.close()
    fake.close()


# T1: the service wires the ledger into the store

def test_the_service_wires_the_purge_ledger_into_the_store_so_a_purged_edition_serves_no_past_text(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.approve("runbook-v1", body="Restart the worker.")
    h.approve("runbook-v2", body="Drain, then restart.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {})
    create_app(h.router, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=h.store, sync=h.engine, purge=h.purge,
               answer_log=AnswerLog(tmp_path / "a.db"))
    assert h.store.superseded_file("runbook-v1") is None and h.router.approved("runbook-v1") is None
    assert "runbook-v1" in h.engine.withdrawn_ids() and "runbook-v1" not in h.router.superseded()
    h.close()
    fake.close()


# T5: the jitter, T6: the re-read after sha_mismatch and each caps guard, M6: backups end inside the hour

class Top(random.Random):
    def uniform(self, a, b):
        return b


def test_a_retry_wait_has_jitter(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    h.purge.worker.rng = Top()
    fake.fault("POST", URL + "/purge", Reply(503, {"error": "unavailable"}), times=1)
    request(h)
    assert abs((prow(h).next_at - h.now[0]) - 1.25) < 1e-6   # 2**0 * 1.25
    h.close()
    fake.close()


def test_a_sha_mismatch_reads_the_record_again_before_the_next_try(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("POST", URL + "/purge", err(503, "unavailable"), times=1)
    request(h)
    fake.tombstones["runbook-v1"]["record_sha256"] = "ab" * 32   # the record changed at the provider after the host read it
    h.now[0] += 600
    h.purge.tick()
    assert prow(h).state == FAILED and prow(h).code == "sha_mismatch"
    h.now[0] += 3700
    h.purge.tick()
    assert prow(h).state == COMPLETE and fake.purge_bodies[-1]["expected_record_sha256"] == "ab" * 32
    h.close()
    fake.close()


def test_a_provider_with_no_capabilities_loaded_is_not_a_purge_target_by_either_guard(tmp_path, monkeypatch):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    fake.fault("POST", URL + "/purge", err(503, "unavailable"), times=1)
    request(h)   # a row that is due at the next pass
    p = h.providers["p0"]
    p.caps = None
    assert supports_purge(p) is False   # the guard in supports_purge alone
    from synapse.knowledge.sync import purge_run
    monkeypatch.setattr(purge_run, "supports_purge", lambda _p: True)   # the worker's own guard alone
    h.now[0] += 600
    h.purge.worker.tick()
    assert not fake.purge_bodies
    h.close()
    fake.close()


def test_backups_that_expire_inside_the_hour_are_read_at_their_expiry_and_a_past_date_waits_the_hour(tmp_path):
    fake = PurgeFake(backups=True)
    h = make(tmp_path, fake)
    worker = h.purge.worker
    receipt = Receipt("x", "pg-1", "2026-12-23T10:00:00Z", "v1", (("backups", "hidden"), ("index", "erased")), None, "2027-01-27")
    midnight = datetime(2027, 1, 27, tzinfo=UTC).timestamp()
    worker.clock = lambda: midnight - 1800
    assert worker._wait(receipt, VERIFIED) == 1800
    worker.clock = lambda: midnight + 5
    assert worker._wait(receipt, VERIFIED) == VERIFIED_POLL_S
    h.close()
    fake.close()


# n11: a request id the ledger already knows says so

def test_a_replayed_request_says_replayed_and_a_first_one_does_not(tmp_path):
    fake = PurgeFake()
    h = make(tmp_path, fake)
    assert request(h)["replayed"] is False
    assert request(h)["replayed"] is True
    assert "replayed" not in h.purge.status("runbook-v1")
    h.close()
    fake.close()
