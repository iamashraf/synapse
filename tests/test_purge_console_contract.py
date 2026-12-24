"""The console's own models read what the knowledge service really sends, built from the engine and not from a hand-written dict."""
import pytest
from ingest_fakes import err
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness

from synapse.console.documents_purge import DryRunOut, PurgeOut
from synapse.knowledge.sync.purge_ledger import HOST

BODY = "The runbook step is to restart the queue worker twice."


@pytest.fixture
def h(tmp_path):
    f = PurgeFake()
    x = PurgeHarness(tmp_path, f)
    x.withdrawn_doc("runbook-v1", body=BODY)
    x.fake = f
    yield x
    x.close()
    f.close()


def test_the_console_models_read_the_dry_run_the_status_and_the_receipt(h):
    assert DryRunOut.model_validate(h.purge.dry_run("runbook-v1", "erasure")).host.scrubbed_answers is True
    out = PurgeOut.model_validate(h.purge.request("runbook-v1", "pr-00000001", "erasure", "owner", "aud-1"))
    assert out.purged and out.purged_at
    status = PurgeOut.model_validate(h.purge.status("runbook-v1"))
    assert status.providers and all(p.overdue is False for p in status.providers)


def test_an_unreachable_provider_dry_run_entry_reads_in_the_console_models(h):
    h.fake.fault("GET", "/v1/documents/runbook-v1", err(503, "unavailable"), times=1)
    dry = DryRunOut.model_validate(h.purge.dry_run("runbook-v1", "retention"))
    assert dry.ready is False and dry.providers[0].error == "provider_unreachable"


def test_an_erasure_leaves_no_record_hash_in_the_ledger_file_or_its_events(h, tmp_path):
    sha = h.fake.tombstones["runbook-v1"]["record_sha256"]
    h.purge.request("runbook-v1", "pr-00000001", "erasure", "owner", "aud-1")
    h.purge.tick()
    assert all(r.expected_sha == "" for r in h.ledger.rows(doc_id="runbook-v1") if r.provider != HOST)
    raw = b"".join(p.read_bytes() for p in (tmp_path / "data").glob("purge.db*"))
    assert sha.encode() not in raw
