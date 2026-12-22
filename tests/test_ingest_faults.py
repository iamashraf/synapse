"""Faults on the write path through the whole engine: a provider that is slow, down, refusing or lying never undoes an approval, never opens the read
breaker, never holds one bad document against the rest, and never lets a document's text or a token reach a log line or the outbox file."""
import asyncio
import json
import logging

import pytest
from ingest_fakes import READ, WRITE, IngestFake, Reply, err
from ingest_harness import Harness

from synapse.knowledge.ground import router as gr
from synapse.knowledge.settings import RetrievalSettings
from synapse.knowledge.sync.outbox import FAILED, PENDING, SYNCED
from synapse.knowledge.sync.plan import Action
from synapse.redteam.ground_fakes import ev

CANARY = "CANARYDOC5521"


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


def send(h, *ids, **kw):
    for i in ids:
        h.approve(i, **kw)
    h.commit(list(ids))


def test_a_429_keeps_its_retry_after_and_is_not_tried_again_before_it(h, fake):
    fake.fault("PUT", "/v1/documents", err(429, "overloaded", **{"Retry-After": "40"}))
    send(h, "wire-fees")
    row = h.row("wire-fees")
    assert row.state == PENDING and row.next_at >= h.now[0] + 40 and row.code == "overloaded"
    h.now[0] += 20
    h.tick()   # the provider asked for 40 s
    assert fake.docs == {}
    h.now[0] += 60
    h.providers["p0"].write_breaker.success()
    h.tick()
    assert "wire-fees" in fake.docs


def test_a_write_failure_never_opens_the_read_breaker_and_search_still_works(h, fake):
    fake.fault("PUT", "/v1/documents", err(503, "unavailable"), times=10)
    fake.ground_evidence = [ev(id="fake:fees@2026-01-01", document_id="fees")]
    for i in ("a-one", "a-two", "a-three", "a-four"):
        send(h, i)
    p = h.providers["p0"]
    assert not p.write_breaker.allow() and p.breaker.failures == 0
    served = asyncio.run(h.router.search(gr.Ask("a wire", "unverified", None, "shared", RetrievalSettings(), ""), 3.0))
    assert served.by == "p0"


def test_a_timeout_and_a_malformed_reply_are_retried_with_a_fixed_code(h, fake):
    fake.fault("PUT", "/v1/documents/slow-one", Reply(200, {}, delay=1.6))
    fake.fault("PUT", "/v1/documents/odd-one", Reply(200, raw=b"not json"))
    send(h, "slow-one", "odd-one")
    assert (h.row("slow-one").state, h.row("slow-one").code) == (PENDING, "timeout")
    assert (h.row("odd-one").state, h.row("odd-one").code) == (PENDING, "json")


def test_the_backoff_grows_and_is_capped(h, fake):
    fake.fault("PUT", "/v1/documents", err(500, "unavailable"), times=100)
    send(h, "wire-fees")
    waits = []
    for _ in range(12):
        h.now[0] = h.row("wire-fees").next_at + 0.001
        h.providers["p0"].write_breaker.success()
        h.tick()
        waits.append(h.row("wire-fees").next_at - h.now[0])
    assert waits[3] > waits[0] and max(waits) <= 300 * 1.25 + 0.01 and h.row("wire-fees").attempts >= 12


@pytest.mark.parametrize("code", ["stale_revision", "revision_conflict"])
def test_a_409_reads_the_document_back_and_repairs_one_revision_up(h, fake, code):
    send(h, "wire-fees")
    fake.docs["wire-fees"]["revision"] = 5
    fake.docs["wire-fees"]["record_sha256"] = "f" * 64   # the provider's copy differs from ours
    fake.fault("PUT", "/v1/documents/wire-fees", err(409, code))
    h.tick()
    assert fake.docs["wire-fees"]["revision"] == 6 and h.row("wire-fees").state == SYNCED
    assert [json.loads(c[3]).get("revision") for c in fake.calls("PUT")] == [None, 6, 6]


def test_a_409_is_marked_done_only_when_the_read_back_matches_what_we_hold(h, fake):
    send(h, "wire-fees")
    p, want = h.providers["p0"], h.engine.snapshot()["wire-fees"]
    fake.fault("PUT", "/v1/documents/wire-fees", err(409, "revision_conflict"))
    assert h.engine.sender.send(p, want, Action("wire-fees", "put", None, "missing")) == "synced"   # the provider holds exactly our record
    fake.docs.pop("wire-fees")
    fake.fault("PUT", "/v1/documents/wire-fees", err(409, "revision_conflict"))
    assert h.engine.sender.send(p, want, Action("wire-fees", "put", None, "missing")) == "failed"   # a 409 and nothing to read back is never "done"
    assert h.row("wire-fees").code == "revision_conflict"


def test_one_refused_document_does_not_hold_the_others_or_touch_any_breaker(h, fake):
    fake.fault("PUT", "/v1/documents/bad-doc", err(422, "invalid", "text"))
    fake.fault("PUT", "/v1/documents/big-doc", err(413, "too_large", "text"))
    send(h, "bad-doc", "big-doc", "good-doc")
    assert (h.row("bad-doc").state, h.row("bad-doc").code) == (FAILED, "invalid")
    assert (h.row("big-doc").state, h.row("big-doc").code) == (FAILED, "too_large")
    assert h.row("good-doc").state == SYNCED and h.providers["p0"].write_breaker.allow() and h.providers["p0"].breaker.failures == 0
    assert h.engine.status()["bad-doc"].state == "failed"


def test_a_label_the_provider_will_not_hold_fails_that_document_only(tmp_path):
    f = IngestFake(caps={"ingest_labels": ["public"]})
    x = Harness(tmp_path, f)
    x.approve("secret-one", aud="verified")
    x.approve("open-one", aud="public")
    x.commit(["secret-one", "open-one"])
    assert (x.row("secret-one").state, x.row("secret-one").code) == (FAILED, "label_not_allowed") and x.row("open-one").state == SYNCED
    x.close()
    f.close()


def test_a_credential_fault_pauses_the_providers_writes_and_alerts_once(h, fake, caplog):
    fake.fault("PUT", "/v1/documents", err(401, "unauthorized"), times=50)
    with caplog.at_level(logging.WARNING):
        send(h, "one-doc", "two-doc", "three-doc")
        for _ in range(3):
            h.now[0] += 100
            h.tick()
    alerts = [r for r in caplog.records if "write credentials" in r.getMessage()]
    assert len(alerts) == 1 and all(h.row(i).state == PENDING for i in ("one-doc", "two-doc", "three-doc"))
    assert h.engine.status()["one-doc"].providers[0].code == "unauthorized"
    fake.faults.clear()
    h.now[0] += 1000
    h.providers["p0"].write_breaker.success()
    h.tick()
    assert set(fake.docs) == {"one-doc", "two-doc", "three-doc"}


def test_an_async_provider_answer_of_202_is_pending_until_the_record_is_indexed(h, fake):
    fake.fault("PUT", "/v1/documents/wire-fees", Reply(202, {"id": "wire-fees", "revision": 1, "state": "pending", "index_version": "v0", "poll_after_ms": 5000}))
    send(h, "wire-fees")
    row = h.row("wire-fees")
    assert row.state == PENDING and row.next_at >= h.now[0] + 5
    h.now[0] += 10
    h.tick()
    assert h.row("wire-fees").state == SYNCED


def test_boundary_the_nth_document_is_stored_and_one_past_max_documents_is_refused_for_that_document_only(tmp_path):
    f = IngestFake(caps={"limits": {**IngestFake().caps["limits"], "max_documents": 3}})
    x = Harness(tmp_path, f)
    x.commit([x.approve(f"doc-{i}") or f"doc-{i}" for i in range(4)])
    states = sorted(x.row(f"doc-{i}").state for i in range(4))
    assert states == [FAILED, SYNCED, SYNCED, SYNCED] and len(f.docs) == 3
    x.close()
    f.close()


def test_no_document_text_or_token_reaches_a_log_line_the_outbox_or_a_status(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    f = IngestFake()
    x = Harness(tmp_path, f)
    f.fault("PUT", "/v1/documents/odd-one", Reply(200, raw=b"not json"))
    f.fault("PUT", "/v1/documents/bad-one", err(422, "invalid", "text"))
    f.fault("PUT", "/v1/documents/late-one", err(401, "unauthorized"))
    for i in ("odd-one", "bad-one", "late-one", "good-one"):
        x.approve(i, title=f"Title {CANARY}", body=f"{CANARY} is in the body.")
    x.commit(["odd-one", "bad-one", "late-one", "good-one"])
    x.withdraw("good-one")
    x.commit(["good-one"])
    x.tick()
    seen = caplog.text + repr(x.engine.status())
    x.close()
    assert CANARY not in seen and WRITE not in seen and READ not in seen
    assert CANARY.encode() not in x.db.read_bytes() and WRITE.encode() not in x.db.read_bytes()
    f.close()


PENDING_BODY = {"id": "wire-fees", "revision": 1, "state": "pending", "index_version": "v0", "poll_after_ms": 1000}


def test_a_202_retry_after_header_sets_when_the_provider_is_asked_again(h, fake):
    fake.fault("PUT", "/v1/documents/wire-fees", Reply(202, PENDING_BODY, {"Retry-After": "60"}))
    send(h, "wire-fees")
    assert h.row("wire-fees").next_at >= h.now[0] + 60


def test_a_record_an_async_provider_never_finishes_is_failed_after_its_age_limit_and_not_before(h, fake):
    fake.fault("PUT", "/v1/documents/wire-fees", Reply(202, PENDING_BODY), times=99)
    send(h, "wire-fees")
    assert h.row("wire-fees").state == PENDING
    h.now[0] += 899
    h.tick()
    assert h.row("wire-fees").state == PENDING   # at the limit, not past it
    h.now[0] += 2
    h.tick()
    row = h.row("wire-fees")
    assert (row.state, row.code) == (FAILED, "pending_timeout")
    assert h.engine.status()["wire-fees"].state == "failed"
    puts = len(fake.calls("PUT"))
    h.tick()
    assert len(fake.calls("PUT")) == puts and h.row("wire-fees").code == "pending_timeout"   # given up: not asked again until the hourly retry
    h.now[0] += 3601
    h.tick()   # the hour is up: it is asked again, and is pending again
    assert len(fake.calls("PUT")) == puts + 1 and h.row("wire-fees").state == PENDING


def test_a_record_pending_in_the_providers_list_also_fails_after_the_limit(h, fake):
    send(h, "wire-fees")
    fake.docs["wire-fees"]["state"] = "pending"   # the provider lists it as still being built
    h.outbox.note("wire-fees", "p0", "put", h.engine.snapshot()["wire-fees"].fingerprint)
    h.outbox.retry("wire-fees", "p0", "put", h.engine.snapshot()["wire-fees"].fingerprint, "pending", h.now[0])
    h.now[0] += 1000
    h.tick()
    assert (h.row("wire-fees").state, h.row("wire-fees").code) == (FAILED, "pending_timeout")
