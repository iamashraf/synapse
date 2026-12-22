"""The bank's own documents, put to every provider that takes documents by one script that uses the same client (not the console)."""
import pytest
from ingest_fakes import IngestFake, err
from ingest_harness import FM, Harness

from synapse.knowledge.ground.config import Route
from synapse.knowledge.sync.bank import ingest_bank, main


@pytest.fixture
def fake():
    f = IngestFake()
    yield f
    f.close()


@pytest.fixture
def h(tmp_path, fake):
    x = Harness(tmp_path, fake)
    (x.store.bank / "card-fees.md").write_text(FM.format(aud="public", extra="", title="Card fees", body="The fee is twelve pounds."), encoding="utf-8")
    (x.store.bank / "wire-fees.md").write_text(FM.format(aud="verified", extra="", title="Wire fees", body="A wire costs forty pounds."), encoding="utf-8")
    yield x
    x.close()


def test_the_bank_is_put_once_and_a_second_run_changes_nothing(h, fake):
    first = ingest_bank(h.store, h.router, h.outbox)
    assert first == {"p0": {"wanted": 2, "synced": 2, "pending": 0, "failed": 0}}
    assert set(fake.docs) == {"card-fees", "wire-fees"}
    puts = len(fake.calls("PUT"))
    assert ingest_bank(h.store, h.router, h.outbox)["p0"]["synced"] == 2
    assert len(fake.calls("PUT")) == puts


def test_a_dry_run_sends_nothing_and_says_what_it_would_put(h, fake):
    out = ingest_bank(h.store, h.router, h.outbox, dry_run=True)
    assert out == {"p0": {"wanted": 2, "synced": 0, "pending": 2, "failed": 0, "unrouted": 0}}
    assert fake.docs == {} and fake.calls("PUT") == []


def test_a_dry_run_counts_the_documents_a_pass_would_unroute_per_provider(tmp_path, capsys, monkeypatch):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0")])
    try:
        (x.store.bank / "card-fees.md").write_text(FM.format(aud="public", extra="", title="Card fees", body="The fee is twelve pounds."), encoding="utf-8")
        ingest_bank(x.store, x.router, x.outbox)
        assert "card-fees" in a.docs
        x.router.routes = [Route(primary="p1")]   # the route moved: p0 holds a document it no longer should
        out = ingest_bank(x.store, x.router, x.outbox, dry_run=True)
        assert out["p0"]["unrouted"] == 1 and out["p1"]["unrouted"] == 0
        monkeypatch.setattr("synapse.knowledge.sync.bank.open_all", lambda: (x.store, x.router, x.outbox))
        main(["--dry-run"])
        assert "p0: wanted=0 synced=0 pending=0 failed=0 unrouted=1" in capsys.readouterr().out
    finally:
        x.close()
        a.close()
        b.close()


def test_a_provider_that_refuses_one_document_is_counted_failed_and_the_other_goes_in(h, fake):
    fake.fault("PUT", "/v1/documents", err(422, "too_large"), times=1)
    out = ingest_bank(h.store, h.router, h.outbox)["p0"]
    assert (out["synced"], out["failed"]) == (1, 1)


def test_a_provider_without_ingest_is_skipped_and_named(tmp_path, fake):
    r = Harness(tmp_path, fake, write=False)
    try:
        assert ingest_bank(r.store, r.router, r.outbox) == {}
    finally:
        r.close()


def test_the_command_exits_nonzero_when_something_is_left_and_prints_counts_only(h, fake, capsys, monkeypatch):
    fake.fault("PUT", "/v1/documents", err(503, "unavailable"), times=9)
    monkeypatch.setattr("synapse.knowledge.sync.bank.open_all", lambda: (h.store, h.router, h.outbox))
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "p0" in out and "failed" in out and "twelve pounds" not in out
