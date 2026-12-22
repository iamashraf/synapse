"""The dry run at upload (contract I5, review M1): a document a provider would refuse is turned away before a human approves it."""
import pytest
from ingest_fakes import IngestFake, err
from ingest_harness import FM, Harness

from synapse.knowledge.sync.dryrun import check_draft

LIMIT = 2000   # the fake's max_document_bytes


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


def draft(h, id="wire-fees", body="A wire costs twelve pounds.", aud="public", title="Fees"):
    (h.store.drafts / f"{id}.md").write_text(FM.format(aud=aud, extra="", title=title, body=body).replace("approved_by: gov-team", "approved_by: draft"), encoding="utf-8")


def put_body(h, n):
    """A draft whose body is exactly n UTF-8 bytes."""
    head = "# Fees\n\n"
    (h.store.drafts / "wire-fees.md").write_text(f"---\naudience: public\napproved_by: draft\neffective_date: 2026-01-01\n---\n{head}{'x' * (n - len(head) - 1)}\n", encoding="utf-8")


def test_a_good_draft_passes_and_nothing_is_stored(h, fake):
    draft(h)
    assert check_draft(h.engine, "wire-fees") is None
    assert fake.docs == {} and fake.calls("PUT")[0][1].endswith("?dry_run=true")


def test_a_body_of_exactly_the_providers_limit_passes_and_one_byte_more_is_refused_without_asking(h, fake):
    put_body(h, LIMIT)
    assert check_draft(h.engine, "wire-fees") is None
    put_body(h, LIMIT + 1)
    calls = len(fake.calls("PUT"))
    assert check_draft(h.engine, "wire-fees") == "provider too large" and len(fake.calls("PUT")) == calls


def test_a_reserved_id_is_refused_locally(h, fake):
    draft(h, id="index")
    assert check_draft(h.engine, "index") == "provider refused" and fake.calls("PUT") == []


def test_a_label_outside_the_providers_allowlist_is_refused_locally(tmp_path):
    f = IngestFake(caps={"ingest_labels": ["verified"]})
    x = Harness(tmp_path, f)
    draft(x, aud="public")
    assert check_draft(x.engine, "wire-fees") == "provider label" and f.calls("PUT") == []
    draft(x, aud="verified")
    assert check_draft(x.engine, "wire-fees") is None
    x.close()
    f.close()


def test_a_shape_the_provider_refuses_is_refused_by_its_dry_run(h, fake):
    fake.fault("PUT", "/v1/documents", err(422, "invalid", "text"))
    draft(h)
    assert check_draft(h.engine, "wire-fees") == "provider refused"


def test_a_provider_that_is_down_leaves_the_draft_unchecked_and_the_upload_stands(h, fake):
    fake.fault("PUT", "/v1/documents", err(503, "unavailable"))
    draft(h)
    assert check_draft(h.engine, "wire-fees") is None


def test_a_credential_fault_leaves_it_unchecked_and_pauses_the_providers_writes(h, fake):
    fake.fault("PUT", "/v1/documents", err(401, "unauthorized"))
    draft(h)
    assert check_draft(h.engine, "wire-fees") is None and not h.providers["p0"].write_breaker.allow()


def test_a_read_only_provider_is_never_asked(tmp_path, fake):
    x = Harness(tmp_path, fake, write=False)
    draft(x)
    assert check_draft(x.engine, "wire-fees") is None and fake.calls() == []
    x.close()
