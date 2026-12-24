"""The bank's own documents, put to every provider that takes documents by one script that uses the same client (not the console)."""
import json

import pytest
from ingest_fakes import IngestFake, err
from ingest_harness import FM, Harness

from synapse.knowledge.ground.config import Route
from synapse.knowledge.sync.bank import ingest_bank, main
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.reconcile import ALLOW_SUPERSEDE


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


@pytest.fixture
def allow(monkeypatch):
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")


def _edition(h):
    (h.store.bank / "card-fees-2025.md").write_text(DOC.format(d="2025-01-01", extra="superseded_by: card-fees\n", t="Card fees 2025", b="The fee was ten pounds."), encoding="utf-8")


def _hold(*fakes, ids=("card-fees-2025",)):
    """These ids are live at the provider, as if it had been sent them earlier."""
    for f in fakes:
        for i in ids:
            f.docs[i] = {"revision": 1, "content_sha256": "1" * 64, "record_sha256": "1" * 64, "labels": ["public"], "text": "# Old\n\nOld.\n"}


def _put_bodies(fake):
    return [(c[1], json.loads(c[3])) for c in fake.calls("PUT") if "dry_run" not in c[1]]


def test_a_superseded_edition_is_never_put_and_its_new_edition_withdraws_it_in_one_put(h, fake, allow):
    _edition(h)
    _hold(fake)
    first = ingest_bank(h.store, h.router, h.outbox)
    assert first == {"p0": {"wanted": 2, "synced": 2, "pending": 0, "failed": 0, "withdraws": 1}}
    assert set(fake.docs) == {"card-fees", "wire-fees"} and "card-fees-2025" in fake.tombstones
    sent = _put_bodies(fake)
    assert not any(path.endswith("/card-fees-2025") for path, _ in sent) and len(sent) == 2
    assert dict(sent)["/v1/documents/card-fees"]["supersedes"] == ["card-fees-2025"]
    assert all("supersedes" not in body for path, body in sent if not path.endswith("/card-fees"))
    assert fake.calls("DELETE") == []


def test_a_second_run_sends_nothing_and_the_old_edition_is_not_a_conflict(h, fake, allow):
    _edition(h)
    _hold(fake)
    ingest_bank(h.store, h.router, h.outbox)
    before = len(fake.log)
    assert ingest_bank(h.store, h.router, h.outbox)["p0"]["failed"] == 0
    assert [c for c in fake.log[before:] if c[0] in ("PUT", "DELETE")] == []


def test_a_provider_that_holds_both_editions_live_is_repaired_by_one_revised_put(h, fake, allow):
    ingest_bank(h.store, h.router, h.outbox)
    (h.store.bank / "card-fees-2025.md").write_text(DOC.format(d="2025-01-01", extra="", t="Card fees 2025", b="The fee was ten pounds."), encoding="utf-8")
    ingest_bank(h.store, h.router, h.outbox)
    assert set(fake.docs) == {"card-fees", "wire-fees", "card-fees-2025"}   # the state the old bug left behind
    (h.store.bank / "card-fees-2025.md").write_text(DOC.format(d="2025-01-01", extra="superseded_by: card-fees\n", t="Card fees 2025", b="The fee was ten pounds."), encoding="utf-8")
    n = len(fake.calls("PUT"))
    out = ingest_bank(h.store, h.router, h.outbox)
    assert out["p0"]["failed"] == 0 and set(fake.docs) == {"card-fees", "wire-fees"} and "card-fees-2025" in fake.tombstones
    new = [json.loads(c[3]) for c in fake.calls("PUT")[n:]]
    assert len(new) == 1 and new[0]["supersedes"] == ["card-fees-2025"] and new[0]["revision"] == 2 and fake.calls("DELETE") == []


def test_a_dry_run_counts_the_new_edition_and_not_the_superseded_one(h, fake):
    _edition(h)
    _hold(fake)
    out = ingest_bank(h.store, h.router, h.outbox, dry_run=True)
    assert out == {"p0": {"wanted": 2, "synced": 0, "pending": 2, "failed": 0, "unrouted": 0, "withdraws": 1}}
    assert set(fake.docs) == {"card-fees-2025"} and fake.calls("PUT") == []


DOC = "---\naudience: public\napproved_by: gov-team\neffective_date: {d}\n{extra}---\n# {t}\n\n{b}\n"


def _bank(h, id, d, by=None, body="A fee."):
    (h.store.bank / f"{id}.md").write_text(DOC.format(d=d, extra=f"superseded_by: {by}\n" if by else "", t=id, b=body), encoding="utf-8")


@pytest.fixture
def run(h, monkeypatch, capsys):
    monkeypatch.setattr("synapse.knowledge.sync.bank.open_all", lambda: (h.start(), (h.store, h.router, h.outbox))[1])
    return lambda *a: (main(list(a)), capsys.readouterr().out)[0:2]


def _clean(h):
    for p in h.store.bank.glob("*.md"):
        p.unlink()


def test_two_files_naming_each_other_are_an_error_nothing_is_tombstoned_and_the_exit_is_not_zero(h, fake, run, allow):
    _clean(h)
    _bank(h, "fees-a", "2026-01-01", by="fees-b")
    _bank(h, "fees-b", "2026-02-01", by="fees-a")
    code, out = run()
    assert code != 0 and set(fake.docs) == {"fees-a", "fees-b"} and fake.tombstones == {} and fake.calls("DELETE") == []
    assert "edition_cycle" in out and "fees-a" in out


def test_a_chain_is_one_put_of_the_final_edition_that_lists_every_replaced_id(h, fake, allow):
    _clean(h)
    _bank(h, "fees-a", "2024-01-01", by="fees-b")
    _bank(h, "fees-b", "2025-01-01", by="fees-c")
    _bank(h, "fees-c", "2026-01-01")
    _hold(fake, ids=("fees-a", "fees-b"))
    out = ingest_bank(h.store, h.router, h.outbox)
    assert out["p0"]["failed"] == 0 and set(fake.docs) == {"fees-c"} and set(fake.tombstones) == {"fees-a", "fees-b"}
    sent = _put_bodies(fake)
    assert [p for p, _ in sent] == ["/v1/documents/fees-c"] and sent[0][1]["supersedes"] == ["fees-a", "fees-b"] and fake.calls("DELETE") == []


def test_a_link_to_an_edition_that_is_not_later_is_an_error_and_tombstones_nothing(h, fake, run, allow):
    _clean(h)
    _bank(h, "fees", "2026-01-01", by="fees-2025")   # a typo: the current document names the old one
    _bank(h, "fees-2025", "2025-01-01")
    code, out = run()
    assert code != 0 and set(fake.docs) == {"fees", "fees-2025"} and fake.tombstones == {} and "edition_not_newer" in out


def test_the_dry_run_and_the_counts_list_the_ids_that_will_be_tombstoned(h, fake, run):
    _edition(h)
    _hold(fake)
    out = run("--dry-run")[1]
    assert "withdraws=1 card-fees-2025" in out and fake.tombstones == {} and fake.calls("PUT") == []


def test_a_tombstone_of_an_id_nobody_reviewed_is_refused_unless_this_run_allows_it(h, fake, run, monkeypatch):
    _edition(h)
    _hold(fake)
    code, out = run()
    assert code != 0 and "card-fees-2025" in out and "card-fees" not in fake.docs and fake.tombstones == {}
    assert not [c for c in fake.calls("PUT") if c[1].endswith("/card-fees")]
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
    assert run()[0] == 0 and "card-fees-2025" in fake.tombstones
    monkeypatch.delenv(ALLOW_SUPERSEDE)
    assert run()[0] == 0   # already withdrawn at the provider: nothing left to review


def test_more_replaced_ids_than_the_provider_takes_fail_before_any_put(h, fake, allow):
    _clean(h)
    _bank(h, "fees", "2026-01-01")
    for i in range(17):
        _bank(h, f"fees-old{i:02d}", "2025-01-01", by="fees")
    _hold(fake, ids=[f"fees-old{i:02d}" for i in range(17)])
    out = ingest_bank(h.store, h.router, h.outbox)
    assert out["p0"]["failed"] == 1 and not [c for c in fake.calls("PUT") if c[1].endswith("/fees")] and fake.tombstones == {}


def test_the_providers_own_supersedes_limit_is_the_one_that_counts(tmp_path, allow):
    f = IngestFake(caps={"limits": {**IngestFake().caps["limits"], "max_supersedes": 1}})
    x = Harness(tmp_path, f)
    try:
        _bank(x, "fees", "2026-01-01")
        _bank(x, "fees-a", "2025-01-01", by="fees")
        _bank(x, "fees-b", "2025-01-01", by="fees")
        _hold(f, ids=("fees-a", "fees-b"))
        assert ingest_bank(x.store, x.router, x.outbox)["p0"]["failed"] == 1 and f.tombstones == {}
    finally:
        x.close()
        f.close()


def test_a_bank_file_naming_an_approved_upload_is_refused_and_nothing_flips_between_the_two_writers(h, fake, run, allow):
    _clean(h)
    h.approve("up-fees")
    _bank(h, "old-fees", "2025-01-01", by="up-fees")
    code, out = run()
    assert code != 0 and "edition_cross_root" in out
    for _ in range(2):
        run()
        h.start()
        h.tick()
    assert [c[1] for c in fake.calls("PUT") if "dry_run" not in c[1]].count("/v1/documents/up-fees") == 1 and fake.tombstones == {}


# --- a plain DELETE of a front-matter old id is a supersede delete too (re-review B1, M1, m1, m2) ---

def _both_live_then_link(h, run):
    """Both editions put as plain documents (the state the old bug left), then the front-matter link is added."""
    _clean(h)
    _bank(h, "fees-2025", "2025-01-01")
    _bank(h, "fees", "2026-01-01")
    assert run()[0] == 0
    _bank(h, "fees-2025", "2025-01-01", by="fees")


def test_a_provider_that_omits_record_sha256_never_gets_a_plain_delete_of_a_linked_id(tmp_path, monkeypatch, run, h, fake):
    orig = IngestFake.state
    monkeypatch.setattr(IngestFake, "state", lambda self, id, rec, withdrawn=False: {k: v for k, v in orig(self, id, rec, withdrawn).items() if k != "record_sha256"})
    _both_live_then_link(h, run)
    for allowed in (False, True):   # the new edition is not confirmed in step by record_sha256: left alone even when allowed
        if allowed:
            monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
        code = run()[0]
        assert code == 1 and fake.calls("DELETE") == [] and fake.tombstones == {} and set(fake.docs) == {"fees-2025", "fees"}


def test_a_linked_id_is_never_deleted_where_its_new_edition_is_not_routed(tmp_path, monkeypatch, capsys):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(name="cards", tags=["cards"], primary="p1"), Route(name="default", primary="p0")])
    try:
        monkeypatch.setattr("synapse.knowledge.sync.bank.open_all", lambda: (x.start(), (x.store, x.router, x.outbox))[1])
        monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
        _clean(x)
        (x.store.bank / "fees-2025.md").write_text(DOC.format(d="2025-01-01", extra="tags: cards\n", t="o", b="A fee."), encoding="utf-8")
        _bank(x, "fees", "2026-01-01")
        assert main([]) == 0
        (x.store.bank / "fees-2025.md").write_text(DOC.format(d="2025-01-01", extra="superseded_by: fees\ntags: cards\n", t="o", b="A fee."), encoding="utf-8")
        capsys.readouterr()
        main([])
        monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
        assert main([]) == 1   # p1 holds the old id and never hears about its edition: reported, not deleted
        assert "fees-2025" in b.docs and b.calls("DELETE") == [] and "fees-2025" not in b.tombstones
    finally:
        x.close()
        a.close()
        b.close()


def test_an_unconfirmed_link_is_retried_at_once_when_its_edition_becomes_confirmed(monkeypatch, run, h, fake):
    orig = IngestFake.state
    monkeypatch.setattr(IngestFake, "state", lambda self, id, rec, withdrawn=False: {k: v for k, v in orig(self, id, rec, withdrawn).items() if k != "record_sha256"})
    _both_live_then_link(h, run)
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
    assert run()[0] == 1 and fake.calls("DELETE") == []   # supersede_unconfirmed: a conflict row
    monkeypatch.setattr(IngestFake, "state", orig)   # the provider now confirms the edition by its record hash
    h.start()
    h.engine.include_bank = True
    fake.docs["fees"]["record_sha256"] = h.engine.snapshot()["fees"].doc.record_sha256   # in step, yet the old id is still live: the plain DELETE path
    assert run()[0] == 0 and [c[1].split("?")[0] for c in fake.calls("DELETE")] == ["/v1/documents/fees-2025"]   # no hour of backing off


def _resurrect_old(h, fake, run, monkeypatch):
    """The edition is in step with its supersedes record, yet the provider holds the old id live: the plain DELETE path."""
    _both_live_then_link(h, run)
    old = dict(fake.docs["fees-2025"])
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
    assert run()[0] == 0 and "fees-2025" in fake.tombstones
    fake.tombstones.pop("fees-2025")
    fake.docs["fees-2025"] = old
    monkeypatch.delenv(ALLOW_SUPERSEDE)


def test_a_plain_delete_of_a_linked_id_is_refused_listed_and_needs_the_allow(h, fake, run, monkeypatch):
    _resurrect_old(h, fake, run, monkeypatch)
    code, out = run("--dry-run")
    assert "withdraws=1 fees-2025" in out and fake.calls("DELETE") == []
    code, out = run()
    assert code == 1 and fake.calls("DELETE") == [] and "fees-2025" in fake.docs
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
    assert run()[0] == 0 and [c[1].split("?")[0] for c in fake.calls("DELETE")] == ["/v1/documents/fees-2025"]


def test_a_refused_edition_is_failed_with_its_code_and_the_run_exits_1_never_synced(h, fake, run, monkeypatch):
    _both_live_then_link(h, run)   # the provider already holds the new edition: a stale synced row must not hide the refusal
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
    code, out = run()
    assert code == 1 and "fees: wanted=1 synced=0" not in out
    h.start()   # main closed the outbox
    h.engine.include_bank = True
    row = next(r for r in h.outbox.rows() if r.doc_id == "fees")
    assert (row.state, row.code) == ("failed", "supersede_refused")
    assert h.engine.status()["fees"].providers[0].code == "supersede_refused"
    assert set(fake.docs) == {"fees-2025", "fees"} and fake.tombstones == {}


def test_a_refused_link_is_logged_once_not_on_every_tick_and_status_call(h, fake, run, monkeypatch, caplog):
    _both_live_then_link(h, run)
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
    _bank(h, "fees-old", "2025-01-01", by="fees-old")   # a refused link too (self link)
    h.start()
    h.engine.include_bank = True
    caplog.set_level("ERROR")
    for _ in range(3):
        h.tick()
    h.engine.status()
    h.engine.status()
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("supersede_refused" in m for m in msgs) == 1 and sum("edition link refused" in m for m in msgs) == 1


def test_max_supersedes_zero_means_zero_so_the_edition_fails_before_any_put(tmp_path, allow):
    f = IngestFake(caps={"limits": {**IngestFake().caps["limits"], "max_supersedes": 0}})   # 0 is a limit, not "unset": a provider that declares it takes no replaced ids (rejecting it at caps load would also stop its reads)
    x = Harness(tmp_path, f)
    try:
        _clean(x)
        _bank(x, "fees", "2026-01-01")
        _bank(x, "o1", "2025-01-01", by="fees")
        _hold(f, ids=("o1",))
        assert ingest_bank(x.store, x.router, x.outbox)["p0"]["failed"] == 1 and f.tombstones == {} and not [c for c in f.calls("PUT") if c[1].endswith("/fees")]
    finally:
        x.close()
        f.close()


# --- supersedes per provider: an id the provider never held is not sent to it ---

def test_a_provider_that_never_held_the_old_id_gets_the_edition_without_supersedes_and_no_tombstone(h, fake, monkeypatch, run):
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)   # nothing is withdrawn there, so nothing needs the allow
    _edition(h)
    assert run()[0] == 0
    assert set(fake.docs) == {"card-fees", "wire-fees"} and fake.tombstones == {} and fake.calls("DELETE") == []
    assert "supersedes" not in dict(_put_bodies(fake))["/v1/documents/card-fees"]


def test_a_second_run_after_a_dropped_supersedes_sends_nothing(h, fake, monkeypatch, run):
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
    _edition(h)
    run()
    before = len(fake.log)
    assert run()[0] == 0 and [c for c in fake.log[before:] if c[0] in ("PUT", "DELETE")] == [] and fake.tombstones == {}


def test_a_provider_that_holds_the_old_id_still_gets_it_and_still_needs_the_allow(h, fake, run, monkeypatch):
    _edition(h)
    _hold(fake)
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
    assert run()[0] == 1 and fake.tombstones == {} and "card-fees" not in fake.docs   # refused: a tombstone is final
    monkeypatch.setenv(ALLOW_SUPERSEDE, "1")
    assert run()[0] == 0 and dict(_put_bodies(fake))["/v1/documents/card-fees"]["supersedes"] == ["card-fees-2025"] and "card-fees-2025" in fake.tombstones


def test_two_providers_with_different_holdings_get_different_records_and_are_both_in_step(tmp_path, allow):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0", fallback=["p1"])])
    try:
        (x.store.bank / "card-fees.md").write_text(FM.format(aud="public", extra="", title="Card fees", body="The fee is twelve pounds."), encoding="utf-8")
        _edition(x)
        _hold(a)
        out = ingest_bank(x.store, x.router, x.outbox)
        assert out["p0"]["failed"] == out["p1"]["failed"] == 0 and out["p0"]["synced"] == out["p1"]["synced"] == 1
        assert dict(_put_bodies(a))["/v1/documents/card-fees"]["supersedes"] == ["card-fees-2025"] and "card-fees-2025" in a.tombstones
        assert "supersedes" not in dict(_put_bodies(b))["/v1/documents/card-fees"] and b.tombstones == {}
        assert a.docs["card-fees"]["record_sha256"] != b.docs["card-fees"]["record_sha256"]
        ingest_bank(x.store, x.router, x.outbox)
        assert len(a.calls("PUT")) == 1 and len(b.calls("PUT")) == 1 and b.calls("DELETE") == a.calls("DELETE") == []
        assert x.outbox.get("card-fees", "p0").fingerprint == x.outbox.get("card-fees", "p1").fingerprint   # one want, one outbox key
    finally:
        x.close()
        a.close()
        b.close()


def test_the_dry_run_shows_per_provider_which_supersedes_would_be_sent_and_which_dropped(tmp_path, capsys, monkeypatch):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0", fallback=["p1"])])
    try:
        (x.store.bank / "card-fees.md").write_text(FM.format(aud="public", extra="", title="Card fees", body="The fee is twelve pounds."), encoding="utf-8")
        _edition(x)
        _hold(a)
        monkeypatch.setattr("synapse.knowledge.sync.bank.open_all", lambda: (x.store, x.router, x.outbox))
        main(["--dry-run"])
        out = capsys.readouterr().out
        assert "p0: edition card-fees supersedes sent=card-fees-2025 dropped=-" in out and "p1: edition card-fees supersedes sent=- dropped=card-fees-2025" in out
        assert "withdraws=1 card-fees-2025" in out.split("p1:")[0] and "withdraws" not in out.split("p1:")[1]
        assert a.tombstones == b.tombstones == {} and a.calls("PUT") == b.calls("PUT") == []
    finally:
        x.close()
        a.close()
        b.close()


# --- a list that failed or lags is not "holds nothing" ---

def _list_fails(fake, times=9):
    fake.fault("GET", "/v1/documents", err(503, "unavailable"), times=times)


def test_a_dry_run_whose_list_failed_says_so_lists_no_withdrawal_and_exits_nonzero(h, fake, run, monkeypatch):
    _edition(h)
    _hold(fake)
    _list_fails(fake)
    code, out = run("--dry-run")
    assert code == 1 and "p0: list failed" in out
    assert "withdraws" not in out and "dropped" not in out and "supersedes" not in out and fake.calls("PUT") == []


def test_a_real_run_whose_list_failed_plans_no_supersedes_or_delete_and_exits_nonzero(h, fake, run, allow):
    _edition(h)
    _hold(fake)
    _list_fails(fake)
    code, out = run()
    assert code == 1 and "p0: list failed" in out
    assert fake.calls("PUT") == [] and fake.calls("DELETE") == [] and fake.tombstones == {}


def test_a_real_run_whose_first_list_failed_does_not_run_a_pass_on_a_second_list(h, fake, run, allow):
    _edition(h)
    _hold(fake)
    _list_fails(fake, times=1)
    code, out = run()
    assert code == 1 and "p0: list failed" in out
    assert fake.calls("PUT") == [] and fake.calls("DELETE") == [] and fake.tombstones == {}


def _lag(h, fake, run):
    """The old id was sent and synced, then the provider's list stops showing it; the link is added after."""
    ingest_bank(h.store, h.router, h.outbox)
    _bank(h, "card-fees-2025", "2025-01-01")
    ingest_bank(h.store, h.router, h.outbox)
    gone = fake.docs.pop("card-fees-2025")
    _edition(h)
    return gone


def test_an_old_id_we_sent_that_the_list_does_not_show_is_reported_waiting_and_exits_nonzero(h, fake, run, allow):
    _lag(h, fake, run)
    code, out = run()
    assert code == 1 and "p0: edition card-fees waiting on a re-list of card-fees-2025" in out and fake.tombstones == {}


def test_a_waiting_old_id_that_appears_is_withdrawn_and_one_that_stays_absent_is_dropped(h, fake, run, allow):
    gone = _lag(h, fake, run)
    run()
    fake.docs["card-fees-2025"] = gone
    code, out = run()
    assert code == 0 and "waiting" not in out and "card-fees-2025" in fake.tombstones and set(fake.docs) == {"card-fees", "wire-fees"}


def test_a_waiting_old_id_that_stays_absent_in_a_complete_list_is_dropped(h, fake, run, allow):
    _lag(h, fake, run)
    assert run()[0] == 1
    code, out = run()
    assert code == 0 and "waiting" not in out and fake.tombstones == {}


# --- an old id a provider never held reads as not held, not pending ---

def test_the_old_id_a_provider_never_held_is_synced_there_not_pending(tmp_path, monkeypatch):
    monkeypatch.delenv(ALLOW_SUPERSEDE, raising=False)
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(primary="p0", fallback=["p1"])])
    try:
        (x.store.bank / "card-fees.md").write_text(FM.format(aud="public", extra="", title="Card fees", body="The fee is twelve pounds."), encoding="utf-8")
        _edition(x)
        ingest_bank(x.store, x.router, x.outbox)
        assert x.outbox.get("card-fees-2025", "p0").state == x.outbox.get("card-fees-2025", "p1").state == "synced"
        bank_view = SyncEngine(x.store, x.router, x.outbox, include_bank=True)   # the console's engine does not list the bank
        assert bank_view.status()["card-fees-2025"].state == "synced"
        bank_view.close()
    finally:
        x.close()
        a.close()
        b.close()
