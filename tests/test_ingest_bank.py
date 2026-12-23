"""The bank's own documents, put to every provider that takes documents by one script that uses the same client (not the console)."""
import json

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


def _edition(h):
    (h.store.bank / "card-fees-2025.md").write_text(FM.format(aud="public", extra="superseded_by: card-fees\n", title="Card fees 2025", body="The fee was ten pounds."), encoding="utf-8")


def _put_bodies(fake):
    return [(c[1], json.loads(c[3])) for c in fake.calls("PUT") if "dry_run" not in c[1]]


def test_a_superseded_edition_is_never_put_and_its_new_edition_withdraws_it_in_one_put(h, fake):
    _edition(h)
    first = ingest_bank(h.store, h.router, h.outbox)
    assert first == {"p0": {"wanted": 2, "synced": 2, "pending": 0, "failed": 0}}
    assert set(fake.docs) == {"card-fees", "wire-fees"} and "card-fees-2025" in fake.tombstones
    sent = _put_bodies(fake)
    assert not any(path.endswith("/card-fees-2025") for path, _ in sent) and len(sent) == 2
    assert dict(sent)["/v1/documents/card-fees"]["supersedes"] == ["card-fees-2025"]
    assert all("supersedes" not in body for path, body in sent if not path.endswith("/card-fees"))
    assert fake.calls("DELETE") == []


def test_a_second_run_sends_nothing_and_the_old_edition_is_not_a_conflict(h, fake):
    _edition(h)
    ingest_bank(h.store, h.router, h.outbox)
    before = len(fake.log)
    assert ingest_bank(h.store, h.router, h.outbox)["p0"]["failed"] == 0
    assert [c for c in fake.log[before:] if c[0] in ("PUT", "DELETE")] == []


def test_a_provider_that_holds_both_editions_live_is_repaired_by_one_revised_put(h, fake):
    ingest_bank(h.store, h.router, h.outbox)
    (h.store.bank / "card-fees-2025.md").write_text(FM.format(aud="public", extra="", title="Card fees 2025", body="The fee was ten pounds."), encoding="utf-8")
    ingest_bank(h.store, h.router, h.outbox)
    assert set(fake.docs) == {"card-fees", "wire-fees", "card-fees-2025"}   # the state the old bug left behind
    (h.store.bank / "card-fees-2025.md").write_text(FM.format(aud="public", extra="superseded_by: card-fees\n", title="Card fees 2025", body="The fee was ten pounds."), encoding="utf-8")
    n = len(fake.calls("PUT"))
    out = ingest_bank(h.store, h.router, h.outbox)
    assert out["p0"]["failed"] == 0 and set(fake.docs) == {"card-fees", "wire-fees"} and "card-fees-2025" in fake.tombstones
    new = [json.loads(c[3]) for c in fake.calls("PUT")[n:]]
    assert len(new) == 1 and new[0]["supersedes"] == ["card-fees-2025"] and new[0]["revision"] == 2 and fake.calls("DELETE") == []


def test_a_dry_run_counts_the_new_edition_and_not_the_superseded_one(h, fake):
    _edition(h)
    out = ingest_bank(h.store, h.router, h.outbox, dry_run=True)
    assert out == {"p0": {"wanted": 2, "synced": 0, "pending": 2, "failed": 0, "unrouted": 0}}
    assert fake.docs == {} and fake.calls("PUT") == []
