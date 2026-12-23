"""The purge client against the fake provider: the purge call, the 410 a verifying GET reads, and the codes a refusal carries."""
import pytest
from ingest_fakes import WRITE
from purge_fakes import PURGE, PurgeFake

from synapse.knowledge.ground.ingest_client import IngestClient, IngestError
from synapse.knowledge.ground.ingest_wire import Doc, WireError
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.ground.purge_wire import dry_run_of, receipt_of, request_body

SHA = "a" * 64
ARGS = {"purge_request_id": "pr-0000001", "expected_record_sha256": SHA, "reason": "retention", "dry_run": False, "audit_id": "aud-1", "approved_by": "owner"}


@pytest.fixture
def fake():
    f = PurgeFake()
    f.tombstones["runbook-v1"] = {"record_sha256": SHA, "content_sha256": SHA, "labels": ["public"], "revision": 1, "withdrawn_index_version": "v0"}
    yield f
    f.close()


def client(fake, token=PURGE):
    return PurgeClient(fake.url, token, timeout_s=1.0)


def test_a_dry_run_changes_nothing_and_lists_what_would_go(fake):
    out = client(fake).purge("runbook-v1", **{**ARGS, "dry_run": True})
    assert out.dry.artifacts == (("index", 4), ("text", 1)) and out.dry.editions == ("runbook-v1",) and out.dry.caches == (("query_cache", 2),)
    assert "runbook-v1" in fake.tombstones and not fake.purged


def test_a_purge_hides_then_erases_and_a_get_reads_the_410_receipt(fake):
    fake.slow = True
    out = client(fake).purge("runbook-v1", **ARGS)
    assert out.receipt.verified and not out.receipt.complete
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
    with pytest.raises(IngestError) as e:
        IngestClient(fake.url, WRITE, timeout_s=1.0).put(Doc("runbook-v1", "text", ("public",), "2026-01-01"))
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


RECEIPT = {"id": "x", "purge_id": "p", "index_version": "v", "stores": {"index": "erased"}}


@pytest.mark.parametrize(("sent", "kept"), [("2026-12-23T10:00:00Z", "2026-12-23T10:00:00Z"), ("2026-12-23T10:00:00+00:00", "2026-12-23T10:00:00Z"),
                                            ("2026-12-23T10:00:00.123456+00:00", "2026-12-23T10:00:00.123456Z"), ("2026-12-23T10:00:00.123456789Z", "2026-12-23T10:00:00.123456789Z")])
def test_a_receipt_stamp_in_either_utc_form_is_kept_as_one_ending_in_z(sent, kept):
    assert receipt_of({**RECEIPT, "purged_at": sent}).purged_at == kept


@pytest.mark.parametrize("bad", ["2026-12-23T10:00:00+01:00", "2026-12-23T10:00:00", "2026-13-45T10:00:00Z", "2026-12-23T25:00:00Z", "2026-12-23T10:00:00.Z", 5, None])
def test_a_receipt_stamp_that_is_not_utc_or_not_a_time_is_refused(bad):
    with pytest.raises(WireError):
        receipt_of({**RECEIPT, "purged_at": bad})


@pytest.mark.parametrize("stamp", ["offset", "fraction"])
def test_the_stamps_citetrail_and_citemind_send_are_read_through_the_client(stamp):
    fake = PurgeFake(stamp=stamp)
    fake.tombstones["runbook-v1"] = {"record_sha256": SHA, "content_sha256": SHA, "labels": ["public"], "revision": 1, "withdrawn_index_version": "v0"}
    try:
        assert client(fake).purge("runbook-v1", **ARGS).receipt.purged_at.endswith("Z")
        assert client(fake).state("runbook-v1").purged_at.endswith("Z")   # the GET 410 reads the same
    finally:
        fake.close()


def test_a_dry_run_with_no_caches_or_artifacts_reads_as_empty_but_a_null_is_refused():
    base = {"id": "x", "state": "withdrawn", "editions": ["x"]}
    out = dry_run_of(base)
    assert out.caches == () and out.artifacts == ()
    for key in ("caches", "artifacts"):
        with pytest.raises(WireError):
            dry_run_of({**base, key: None})


def test_citetrails_dry_run_with_no_caches_is_read_through_the_client():
    fake = PurgeFake(omit_caches=True)
    fake.tombstones["runbook-v1"] = {"record_sha256": SHA, "content_sha256": SHA, "labels": ["public"], "revision": 1, "withdrawn_index_version": "v0"}
    try:
        assert client(fake).purge("runbook-v1", **{**ARGS, "dry_run": True}).dry.caches == ()
    finally:
        fake.close()


def test_the_purge_client_exposes_no_write_route_and_a_blank_token_names_the_purge_token(fake):
    c = client(fake)
    assert not any(hasattr(c, name) for name in ("put", "delete", "list_documents", "get", "call"))
    with pytest.raises(ValueError, match="the purge token is blank"):
        PurgeClient(fake.url, "  ")


def test_our_own_request_failing_its_checks_is_a_config_fault_not_a_transient_one(fake):
    with pytest.raises(IngestError) as e:
        client(fake).purge("runbook-v1", **{**ARGS, "expected_record_sha256": ""})
    assert (e.value.code, e.value.kind) == ("invalid", "config")


def test_a_delete_of_a_purged_id_is_a_200_that_reads_as_withdrawn_and_a_get_of_it_is_a_document_refusal(fake):
    client(fake).purge("runbook-v1", **ARGS)
    writer = IngestClient(fake.url, WRITE, timeout_s=1.0)
    assert writer.delete("runbook-v1").state == "withdrawn"
    with pytest.raises(IngestError) as e:
        writer.get("runbook-v1")
    assert (e.value.code, e.value.status, e.value.kind) == ("purged", 410, "document")
