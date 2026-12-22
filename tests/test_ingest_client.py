"""The write client against the fake provider: every outcome and fault of PUT, DELETE, GET and the list, with the real Synapse types.
No document text, token or response body reaches an error, a repr or a log line."""
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
from ingest_fakes import READ, WRITE, IngestFake, Reply, err

from synapse.knowledge.ground.ingest_client import IngestClient, IngestError
from synapse.knowledge.ground.ingest_wire import Doc

TEXT = "# Fees\n\nA wire costs twelve pounds.\n"
CANARY = "CANARYDOC5521"
DOC = Doc(id="fees", text=TEXT, labels=("public",), effective_date="2026-01-01", approved_by="gov-team")
STATE_PENDING = {"id": "fees", "revision": 1, "state": "pending", "index_version": "v1", "content_sha256": DOC.content_sha256, "record_sha256": DOC.record_sha256}


@pytest.fixture
def fake():
    f = IngestFake()
    yield f
    f.close()


def client(fake, token=WRITE, timeout_s=2.0) -> IngestClient:
    return IngestClient(fake.url, token, timeout_s=timeout_s)


def raised(fn) -> IngestError:
    with pytest.raises(IngestError) as e:
        fn()
    return e.value


def test_put_sends_the_write_token_and_the_contract_body_and_reads_the_state(fake):
    r = client(fake).put(DOC)
    (_, path, headers, raw), = fake.calls("PUT")
    assert (r.status, r.doc.state, r.doc.content_sha256, r.doc.record_sha256) == (200, "indexed", DOC.content_sha256, DOC.record_sha256)
    assert headers["Authorization"] == f"Bearer {WRITE}" and READ not in str(headers)
    assert path == "/v1/documents/fees" and json.loads(raw) == DOC.put_json()


def test_an_exact_repeat_is_a_no_op_with_the_same_index_version(fake):
    first, second = client(fake).put(DOC), client(fake).put(DOC)
    assert first.doc.index_version == second.doc.index_version and len(fake.docs) == 1


def test_a_dry_run_stores_nothing_and_says_valid(fake):
    r = client(fake).put(DOC, dry_run=True)
    assert r.doc is None and fake.docs == {} and fake.calls("PUT")[0][1].endswith("?dry_run=true")


def test_a_dry_run_refusal_names_the_field(fake):
    e = raised(lambda: client(fake).put(Doc(id="index", text=TEXT, labels=("public",), effective_date="2026-01-01"), dry_run=True))
    assert (e.status, e.code, e.field, e.kind) == (422, "invalid", "id", "document")


def test_delete_is_unconditional_repeatable_and_final(fake):
    c = client(fake)
    c.put(DOC)
    a, b = c.delete("fees"), c.delete("fees")
    assert a.state == b.state == "withdrawn" and a.withdrawn_index_version == b.withdrawn_index_version is not None
    e = raised(lambda: c.put(DOC))
    assert (e.status, e.code, e.kind) == (409, "withdrawn", "document")


def test_delete_of_an_unknown_id_is_a_tombstone(fake):
    assert client(fake).delete("never-seen").state == "withdrawn"


def test_delete_unrouted_keeps_nothing_and_the_id_may_return(fake):
    c = client(fake)
    c.put(DOC)
    assert c.delete("fees", reason="unrouted").state == "unrouted"
    assert c.put(DOC).doc.state == "indexed"


def test_a_429_carries_its_retry_after_capped_at_five_minutes(fake):
    fake.fault("PUT", "/v1/documents", err(429, "overloaded", **{"Retry-After": "7"}))
    e = raised(lambda: client(fake).put(DOC))
    assert (e.status, e.retry_after_s, e.kind) == (429, 7.0, "transient")
    fake.fault("PUT", "/v1/documents", err(429, "overloaded", **{"Retry-After": "9999"}))
    assert raised(lambda: client(fake).put(DOC)).retry_after_s == 300.0
    fake.fault("PUT", "/v1/documents", err(429, "overloaded", **{"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}))
    assert raised(lambda: client(fake).put(DOC)).retry_after_s == 0.0   # a date in the past is no wait


@pytest.mark.parametrize("status", [500, 502, 503, 504, 408])
def test_a_server_error_is_retryable_and_never_per_document(fake, status):
    fake.fault("PUT", "/v1/documents", err(status, "unavailable", **({"Retry-After": "2"} if status == 503 else {})))
    e = raised(lambda: client(fake).put(DOC))
    assert e.kind == "transient"


def test_a_timeout_is_retryable(fake, clock_bound):
    fake.fault("PUT", "/v1/documents", Reply(200, {}, delay=1.0))
    start = time.monotonic()
    e = raised(lambda: client(fake, timeout_s=0.3).put(DOC))
    assert e.code == "timeout" and e.kind == "transient"
    assert not clock_bound or time.monotonic() - start < 0.9


@pytest.mark.parametrize("raw,code", [(b"not json", "json"), (b"{}", "schema"), (b"[1]", "schema")])
def test_a_malformed_200_is_a_fixed_code_and_retryable(fake, raw, code):
    fake.fault("PUT", "/v1/documents", Reply(200, raw=raw))
    e = raised(lambda: client(fake).put(DOC))
    assert e.code == code and e.kind == "transient"


def test_a_reply_past_the_body_cap_is_oversize(fake):
    fake.fault("GET", "/v1/documents", Reply(200, raw=b" " * ((1 << 20) + 1)))
    assert raised(lambda: client(fake).get("fees")).code == "oversize"


def test_a_wrong_write_token_is_a_credential_fault_not_a_per_document_one(fake):
    e = raised(lambda: client(fake, token=READ).put(DOC))
    assert (e.status, e.kind) == (401, "credential")


def test_a_403_is_a_credential_fault_unless_it_is_label_not_allowed(fake):
    fake.fault("PUT", "/v1/documents", err(403, "forbidden"))
    assert raised(lambda: client(fake).put(DOC)).kind == "credential"
    fake.fault("PUT", "/v1/documents", err(403, "label_not_allowed"))
    e = raised(lambda: client(fake).put(DOC))
    assert e.kind == "document" and e.code == "label_not_allowed"


def test_a_409_and_a_413_and_a_422_are_per_document(fake):
    for status, code in ((409, "stale_revision"), (409, "revision_conflict"), (413, "too_large"), (422, "sha_mismatch")):
        fake.fault("PUT", "/v1/documents", err(status, code))
        e = raised(lambda: client(fake).put(DOC))
        assert e.kind == "document" and e.code == code


def test_an_unknown_error_code_is_a_fixed_http_code_not_the_providers_text(fake):
    fake.fault("PUT", "/v1/documents", Reply(422, {"error": "Bearer " + CANARY + " with spaces"}))
    e = raised(lambda: client(fake).put(DOC))
    assert e.code == "http_422" and CANARY not in repr(e) + str(e)


def test_a_202_is_pending_with_its_poll_hint(fake):
    fake.fault("PUT", "/v1/documents", Reply(202, {"id": "fees", "revision": 1, "state": "pending", "index_version": "v0", "poll_after_ms": 250}))
    r = client(fake).put(DOC)
    assert (r.status, r.doc.state, r.doc.poll_after_ms) == (202, "pending", 250)


def test_get_of_an_unknown_id_is_none_and_of_a_live_one_its_state(fake):
    c = client(fake)
    assert c.get("fees") is None
    c.put(DOC)
    assert c.get("fees").content_sha256 == DOC.content_sha256


def test_the_list_follows_the_cursor_to_the_end(fake):
    fake.page_size = 2
    c = client(fake)
    for i in range(5):
        c.put(Doc(id=f"doc-{i}", text=TEXT, labels=("public",), effective_date="2026-01-01"))
    assert [d.id for d in c.list_documents()] == [f"doc-{i}" for i in range(5)]
    assert len(fake.calls("GET")) == 3


def test_a_cursor_that_never_ends_is_cut_off_not_followed_forever(fake):
    fake.fault("GET", "/v1/documents", Reply(200, {"documents": [], "next": "same"}), times=1000)
    assert raised(lambda: client(fake).list_documents(max_pages=5)).code == "too_many_pages"


def test_a_document_in_the_list_with_a_bad_shape_is_a_schema_error(fake):
    fake.fault("GET", "/v1/documents", Reply(200, {"documents": [{"id": "x"}]}))
    assert raised(lambda: client(fake).list_documents()).code == "schema"


def test_a_plain_http_url_is_refused_when_the_stack_requires_tls(fake, monkeypatch):
    monkeypatch.setenv("SYNAPSE_REQUIRE_TLS", "1")
    with pytest.raises(ValueError, match="plain http"):
        IngestClient(fake.url, WRITE)


def test_a_blank_token_is_refused_at_construction(fake):
    with pytest.raises(ValueError):
        IngestClient(fake.url, " ")


@pytest.mark.parametrize("fault", [Reply(500, {"error": "unavailable"}), Reply(409, {"error": "withdrawn"}), Reply(200, raw=b"not json"), Reply(401, {"error": "unauthorized"})])
def test_no_text_or_token_reaches_an_error_a_repr_or_a_log_line(fake, caplog, fault):
    caplog.set_level(logging.DEBUG)
    secret = Doc(id="fees", text=f"# Fees\n\n{CANARY} is in the body.\n", labels=("public",), effective_date="2026-01-01")
    fake.fault("PUT", "/v1/documents", fault)
    e = raised(lambda: client(fake, token="tok-canary-write-9917").put(secret))
    seen = repr(e) + str(e) + caplog.text + repr(e.__dict__)
    assert CANARY not in seen and "tok-canary-write-9917" not in seen


def _http_date(seconds_ahead: float) -> str:
    return format_datetime(datetime.now(timezone.utc) + timedelta(seconds=seconds_ahead), usegmt=True)


def test_a_retry_after_given_as_an_http_date_is_honoured_and_capped(fake):
    fake.fault("PUT", "/v1/documents", err(429, "overloaded", **{"Retry-After": _http_date(120)}))
    assert 100 < raised(lambda: client(fake).put(DOC)).retry_after_s <= 120
    fake.fault("PUT", "/v1/documents", err(503, "unavailable", **{"Retry-After": _http_date(86400)}))
    assert raised(lambda: client(fake).put(DOC)).retry_after_s == 300.0
    for junk in ("soon", "Wed, 99 Foo 2026", "-5", "1e9", ""):
        fake.fault("PUT", "/v1/documents", err(503, "unavailable", **{"Retry-After": junk}))
        assert raised(lambda: client(fake).put(DOC)).retry_after_s == 0.0, junk


def test_a_202_hands_back_its_retry_after_header_for_the_poll(fake):
    fake.fault("PUT", "/v1/documents", Reply(202, STATE_PENDING, {"Retry-After": "9"}))
    assert client(fake).put(DOC).retry_after_s == 9.0
