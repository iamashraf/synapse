"""The purge client against the fake provider: the purge call, the 410 a verifying GET reads, and the codes a refusal carries."""
import pytest
from ingest_fakes import WRITE
from purge_fakes import PURGE, PurgeFake

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.purge_wire import WireError, receipt_of, request_body

SHA = "a" * 64
ARGS = dict(purge_request_id="pr-0000001", expected_record_sha256=SHA, reason="retention", dry_run=False, audit_id="aud-1", approved_by="owner")


@pytest.fixture
def fake():
    f = PurgeFake()
    f.tombstones["runbook-v1"] = {"record_sha256": SHA, "content_sha256": SHA, "labels": ["public"], "revision": 1, "withdrawn_index_version": "v0"}
    yield f
    f.close()


def client(fake, token=PURGE):
    from synapse.knowledge.ground.purge_client import PurgeClient
    return PurgeClient(fake.url, token, timeout_s=1.0)


def test_a_dry_run_changes_nothing_and_lists_what_would_go(fake):
    out = client(fake).purge("runbook-v1", **{**ARGS, "dry_run": True})
    assert out.dry.artifacts == (("index", 4), ("text", 1)) and out.dry.editions == ("runbook-v1",) and out.dry.caches == (("query_cache", 2),)
    assert "runbook-v1" in fake.tombstones and not fake.purged


def test_a_purge_hides_then_erases_and_a_get_reads_the_410_receipt(fake):
    fake.slow = True
    out = client(fake).purge("runbook-v1", **ARGS)
    assert out.status == 202 and out.receipt.verified and not out.receipt.complete
    assert client(fake).state("runbook-v1").stores == out.receipt.stores
    fake.advance()
    done = client(fake).state("runbook-v1")
    assert done.complete and set(dict(done.stores).values()) == {"erased"}


def test_the_same_request_id_returns_the_same_receipt_and_another_body_is_a_conflict(fake):
    c = client(fake)
    first = c.purge("runbook-v1", **ARGS).receipt
    assert c.purge("runbook-v1", **ARGS).receipt.purge_id == first.purge_id
    with pytest.raises(IngestError) as e:
        c.purge("runbook-v1", **{**ARGS, "expected_record_sha256": "b" * 64})
    assert (e.value.code, e.value.kind) == ("purge_conflict", "document")


def test_the_write_token_cannot_purge(fake):
    with pytest.raises(IngestError) as e:
        client(fake, WRITE).purge("runbook-v1", **ARGS)
    assert (e.value.code, e.value.kind) == ("forbidden", "credential") and "runbook-v1" in fake.tombstones


def test_a_current_edition_and_a_wrong_hash_are_refused(fake):
    fake.docs["live-doc"] = {}
    with pytest.raises(IngestError) as e:
        client(fake).purge("live-doc", **ARGS)
    assert e.value.code == "current_edition"
    with pytest.raises(IngestError) as e:
        client(fake).purge("runbook-v1", **{**ARGS, "expected_record_sha256": "c" * 64})
    assert e.value.code == "sha_mismatch"


def test_state_of_an_unknown_id_is_none_and_a_put_of_a_purged_id_is_409_purged(fake):
    c = client(fake)
    assert c.state("never-held") is None
    c.purge("runbook-v1", **ARGS)
    from ingest_fakes import WRITE as W
    from synapse.knowledge.ground.ingest_client import IngestClient
    from synapse.knowledge.ground.ingest_wire import Doc
    with pytest.raises(IngestError) as e:
        IngestClient(fake.url, W, timeout_s=1.0).put(Doc("runbook-v1", "text", ("public",), "2026-01-01"))
    assert e.value.code == "purged" and e.value.status == 409


@pytest.mark.parametrize("bad", [{"purge_request_id": "short"}, {"expected_record_sha256": "xyz"}, {"reason": "because"}, {"audit_id": ""}])
def test_a_bad_request_never_reaches_the_wire(fake, bad):
    with pytest.raises(IngestError):
        client(fake).purge("runbook-v1", **{**ARGS, **bad})
    assert not fake.purge_bodies
    with pytest.raises(WireError):
        request_body(**{**ARGS, **bad})


@pytest.mark.parametrize("obj", [{}, {"id": "x", "purge_id": "p", "index_version": "v", "purged_at": "2026-12-23T10:00:00Z", "stores": {"index": "pending"}},
                                 {"id": "x", "purge_id": "p", "index_version": "v", "purged_at": "yesterday", "stores": {"index": "erased"}}])
def test_a_receipt_off_the_schema_is_refused(obj):
    with pytest.raises(WireError):
        receipt_of(obj)


def test_an_unknown_id_gets_a_tombstone_and_the_bound_is_an_error_code(fake):
    out = client(fake).purge("never-seen", **{**ARGS, "expected_record_sha256": "0" * 64})
    assert out.receipt.complete and "never-seen" in fake.purged
    fake.max_tombstones = 0
    with pytest.raises(IngestError) as e:
        client(fake).purge("another-id", **{**ARGS, "expected_record_sha256": "0" * 64})
    assert (e.value.code, e.value.field) == ("too_large", "documents")
