"""The host's own copies of a purged document: answers that quote it, the approved text cache, a purged edition's past text, and a purged id's reuse."""
import logging
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from ingest_fakes import IngestFake
from purge_harness import PurgeHarness

from synapse.knowledge.answer_routes import add_answer_routes
from synapse.knowledge.answerlog import AnswerLog, AnswerRecord
from synapse.knowledge.approved import ApprovedTexts
from synapse.knowledge.docstore import DocRefused
from synapse.knowledge.editions import EditionTable
from synapse.knowledge.sync.purge_local import (
    HOLLOW,
    REMOVED,
    count_answers,
    hollow,
    scrub_answers,
)

DOC = "runbook-v1"
TITLE = "Queue worker restart guide"   # never the id: a lookup by title instead of id finds nothing
SPOKEN = "Restart the queue worker twice, then drain."
NOTE = "the reviewer quotes: restart the queue worker twice"
FRONT = "---\naudience: public\napproved_by: gov-team\neffective_date: {eff}\n{extra}---\n# {title}\n\n{body}\n"


def record(i, spoken=SPOKEN, doc=DOC, cited=True, title=TITLE):
    passage = {"passage_id": f"fake:{doc}#1", "n": 1, "document": title, "effective_date": "2026-01-01", "superseded_by": None, "tags": []}
    if doc:
        passage["doc_id"] = doc
    return AnswerRecord(answer_id=f"{i:032x}", call_id="c1", agent="support", question="What is the step?", passages=[passage],
                        cited=[passage["passage_id"]] if cited else [], spoken=spoken, status="ok", failures=[], checks={"citation": "pass"}, model_calls=1,
                        tokens={"input": 1, "cache_read": 0, "cache_creation": 0, "output": 1}, total_ms=10, created_at="2026-12-20T10:00:00Z")


@pytest.fixture
def log(tmp_path):
    return AnswerLog(tmp_path / "answers.db")


def test_an_answer_is_found_by_the_document_id_when_its_title_differs(log):
    log.add(record(1))
    log.add(record(2, doc="other-doc", title="Other"))
    assert count_answers(log, DOC) == 1 and log.citing(DOC) == [f"{1:032x}"]


def test_an_answer_that_only_showed_the_passage_is_counted_and_scrubbed(log):
    log.add(record(1, cited=False))
    assert count_answers(log, DOC) == 1
    assert scrub_answers(log, DOC) == 1 and log.get(f"{1:032x}")["spoken"] == REMOVED


def test_a_record_from_before_doc_id_was_kept_is_matched_on_the_document_field(log):
    log.add(record(1, doc=None, title=DOC))
    assert count_answers(log, DOC) == 1


def test_an_erasure_masks_the_stored_title_and_the_review_notes_and_keeps_the_citation(log):
    log.add(record(1))
    log.review(f"{1:032x}", "incorrect", "reviewer", NOTE)
    scrub_answers(log, DOC)
    got = log.get(f"{1:032x}")
    assert got["spoken"] == REMOVED and got["passages"][0]["document"] == DOC and got["passages"][0]["passage_id"] == f"fake:{DOC}#1"
    assert got["review"]["note"] == REMOVED and got["review"]["verdict"] == "incorrect"


def test_scrubbing_again_changes_nothing(log):
    log.add(record(1))
    assert scrub_answers(log, DOC) == 1 and scrub_answers(log, DOC) == 0


def test_no_answer_log_is_no_answers():
    assert count_answers(None, DOC) == 0 and scrub_answers(None, DOC) == 0


def test_the_scrubbed_text_is_gone_from_the_database_file_and_its_wal(tmp_path):
    path = tmp_path / "answers.db"
    log = AnswerLog(path)
    reader = sqlite3.connect(path)   # another open connection (the console's read): the wal is not folded into the file when the log's own connection closes
    reader.execute("SELECT count(*) FROM answers").fetchall()
    log.add(record(1))
    log.review(f"{1:032x}", "incorrect", "reviewer", NOTE)
    wal = Path(f"{path}-wal")
    assert b"queue worker" in wal.read_bytes() + path.read_bytes()
    scrub_answers(log, DOC)
    leftovers = path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
    reader.close()
    assert b"queue worker" not in leftovers.lower() and TITLE.encode() not in leftovers


def get_answer(log, gone):
    app = FastAPI()
    add_answer_routes(app, log, None, lambda: gone)
    return TestClient(app).get(f"/answers/{1:032x}")


def test_a_citation_of_a_purged_document_carries_purged_at_whatever_its_title(log):
    log.add(record(1))
    got = get_answer(log, {DOC: "2026-12-23T10:00:00Z"}).json()
    assert got["passages"][0]["purged_at"] == "2026-12-23T10:00:00Z" and got["passages"][0]["document"] == TITLE
    assert "purged_at" not in get_answer(log, {"another-doc": "2026-12-23T10:00:00Z"}).json()["passages"][0]


def test_a_passage_with_a_doc_id_the_record_model_accepts_and_a_stray_key_it_refuses():
    assert record(1).passages[0]["doc_id"] == DOC
    with pytest.raises(ValueError):
        AnswerRecord(**{**record(1).model_dump(), "passages": [{"passage_id": "x", "n": 1, "document": "d", "secret": "y"}]})


@pytest.fixture
def h(tmp_path):
    x = PurgeHarness(tmp_path, IngestFake())
    yield x
    x.close()


def purged_edition(h):
    """v1 replaced by v2 and withdrawn; purged in the ledger, its file hollowed."""
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n", title=TITLE, body=SPOKEN)
    h.approve("runbook-v2", body="Drain, then restart.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    h.ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {})
    h.store.is_purged = h.ledger.purged


def test_hollow_twice_changes_nothing_and_a_missing_file_is_not_an_error(h):
    h.approve("runbook-v1", body=SPOKEN)
    h.withdraw("runbook-v1")
    hollow(h.store, "runbook-v1")
    first = (h.store.withdrawn / "runbook-v1.md").read_text()
    hollow(h.store, "runbook-v1")
    assert (h.store.withdrawn / "runbook-v1.md").read_text() == first and HOLLOW in first and SPOKEN not in first
    (h.store.withdrawn / "runbook-v1.md").unlink()
    hollow(h.store, "runbook-v1")


def test_a_purged_edition_serves_no_past_text_and_is_not_a_replaced_edition(h, tmp_path):
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n", title=TITLE, body=SPOKEN)
    h.approve("runbook-v2", body="Drain, then restart.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    approved, editions = ApprovedTexts(h.store), EditionTable(h.store)
    assert approved("runbook-v1") is not None and "runbook-v1" in editions.superseded_ids()   # before: past-period text is served
    h.ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {})
    h.store.is_purged = h.ledger.purged
    editions = EditionTable(h.store)
    assert h.store.superseded_file("runbook-v1") is None and approved("runbook-v1") is None
    assert "runbook-v1" not in editions.superseded_ids()


def test_hollowing_drops_the_text_from_the_approved_text_cache_at_once(h):
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n", body=SPOKEN)
    h.approve("runbook-v2", body="Drain.")
    h.withdraw("runbook-v1", edition="runbook-v2")
    approved = ApprovedTexts(h.store)
    assert approved("runbook-v1") is not None and "runbook-v1" in approved._cache
    h.ledger.add("runbook-v1", "pr-00000001", "retention", "owner", "aud-1", {})
    h.store.is_purged = h.ledger.purged
    hollow(h.store, "runbook-v1")
    assert "runbook-v1" not in approved._cache


def test_a_purged_superseded_edition_stays_out_of_every_search(h):
    purged_edition(h)
    assert "runbook-v1" in h.engine.snapshot() and "runbook-v1" in h.engine.withdrawn_ids()


def test_upload_and_approve_of_a_purged_id_are_refused_even_if_the_hollow_file_is_lost(h, caplog):
    h.store.is_purged = lambda doc_id: doc_id == "runbook-v1"
    with caplog.at_level(logging.WARNING, logger="synapse.knowledge"), pytest.raises(DocRefused) as e:
        h.store.upload("runbook-v1.md", "IyBUaXRsZQ==", "public", date(2026, 12, 23))
    assert e.value.reason == "already exists" and caplog.text.count("id=runbook-v1") == 1
    (h.store.drafts / "runbook-v1.md").write_text(FRONT.format(eff="2026-01-01", extra="", title="T", body="b").replace("gov-team", "draft"))
    with pytest.raises(DocRefused) as e:
        h.store.approve("runbook-v1", "owner")
    assert e.value.reason == "already exists" and not (h.store.approved / "runbook-v1.md").exists()


def test_an_id_that_is_not_purged_is_uploaded_as_before(h):
    out = h.store.upload("fresh-doc.md", "IyBUaXRsZQoKYSBib2R5Lgo=", "public", date(2026, 12, 23))
    assert out["status"] == "draft"
