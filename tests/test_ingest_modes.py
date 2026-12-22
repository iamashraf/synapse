"""Typed routes in the sync engine: a document goes to the writers of every route it shares a tag with and always to the default route's,
a provider that cannot take documents keeps the whole document read_only, and a document that leaves a provider's route is unrouted there only."""
from ingest_fakes import IngestFake
from ingest_harness import Harness

from synapse.knowledge.ground.config import Route

FOREIGN = {"revision": 1, "content_sha256": "1" * 64, "record_sha256": "2" * 64, "labels": ["public"]}   # an id Synapse has no folder for


def fakes(n, **kw):
    return [IngestFake(**kw) for _ in range(n)]


def close(x, *fs):
    x.close()
    for f in fs:
        f.close()


def typed(tmp_path, *fs):
    """p1 holds guides (tag service), p2 holds fees (tag fees), p0 is the default and holds the whole corpus."""
    return Harness(tmp_path, *fs, routes=[Route(name="guides", tags=["service"], primary="p1", fallback=["p0"]),
                                          Route(name="fees", tags=["fees"], primary="p2", fallback=["p0"]), Route(name="general", primary="p0")])


def test_a_document_reaches_the_writers_of_every_route_it_shares_a_tag_with_and_the_default(tmp_path):
    a, b, c = fakes(3)
    x = typed(tmp_path, a, b, c)
    x.approve("guide", extra="tags: service\n")
    x.approve("fee-table", extra="tags: fees\n")
    x.approve("both", extra="tags: fees service\n")
    x.approve("plain")
    x.commit(["guide", "fee-table", "both", "plain"])
    assert set(a.docs) == {"guide", "fee-table", "both", "plain"}   # the default's writer holds the whole corpus
    assert set(b.docs) == {"guide", "both"} and set(c.docs) == {"fee-table", "both"}
    assert {i: [p.provider for p in s.providers] for i, s in x.engine.status().items()} == {
        "guide": ["p1", "p0"], "fee-table": ["p2", "p0"], "both": ["p1", "p0", "p2"], "plain": ["p0"]}
    close(x, a, b, c)


def test_a_primary_that_cannot_take_documents_keeps_the_documents_state_read_only_never_synced(tmp_path):
    a, b = IngestFake(), IngestFake(caps={"supports": {"ingest": False}})
    x = Harness(tmp_path, a, b, routes=[Route(name="fees", tags=["fees"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    x.approve("fee-table", extra="tags: fees\n")
    x.approve("plain")
    x.commit(["fee-table", "plain"])
    st = x.engine.status()
    assert [(p.provider, p.state) for p in st["fee-table"].providers] == [("p1", "read_only"), ("p0", "synced")]
    assert st["fee-table"].state == "read_only" and "fee-table" in a.docs   # the writer still got it
    assert st["plain"].state == "synced"
    close(x, a, b)


def test_failed_and_pending_still_outrank_read_only(tmp_path):
    a, b = IngestFake(), IngestFake(caps={"supports": {"ingest": False}})
    x = Harness(tmp_path, a, b, routes=[Route(name="fees", tags=["fees"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    x.approve("fee-table", extra="tags: fees\n")
    x.engine.note(["fee-table"])   # noted, not sent
    assert x.engine.status()["fee-table"].state == "pending"
    close(x, a, b)


def test_a_provider_with_no_write_client_is_read_only_too(tmp_path):
    a, b = IngestFake(), IngestFake()
    x = Harness(tmp_path, a, b, routes=[Route(name="fees", tags=["fees"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    x.providers["p1"].ingest = None   # citesearch today: no write_secret_file
    x.approve("fee-table", extra="tags: fees\n")
    x.commit(["fee-table"])
    assert x.engine.status()["fee-table"].state == "read_only" and b.calls("PUT") == []
    close(x, a, b)


def test_a_document_that_loses_a_tag_is_unrouted_from_that_provider_only_and_foreign_ids_stay(tmp_path):
    """The open question, answered by this test: yes, the reconciler removes a document from a provider when its chain changes,
    with the unrouted reason (no tombstone, the id may come back), and it never touches an id it has no folder for."""
    a, b = fakes(2)
    b.docs["foreign"] = dict(FOREIGN)
    x = Harness(tmp_path, a, b, routes=[Route(name="guides", tags=["service"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    x.approve("guide", extra="tags: service\n")
    x.commit(["guide"])
    assert "guide" in a.docs and "guide" in b.docs
    x.approve("guide")   # the tag is removed: the document is now untyped
    x.tick()
    assert "guide" not in b.docs and "guide" not in b.tombstones and "guide" in a.docs
    assert [c[1] for c in b.calls("DELETE")] == [c[1] for c in b.calls("DELETE") if "/guide?" in c[1] and c[1].endswith("reason=unrouted")]   # only the unroute
    assert "foreign" in b.docs and not [c for c in b.calls("DELETE") if "foreign" in c[1]]
    x.approve("guide", extra="tags: service\n")   # and it may come back
    x.tick()
    assert "guide" in b.docs
    close(x, a, b)


def test_a_withdrawn_document_is_never_resurrected_by_a_route_change(tmp_path):
    a, b = fakes(2)
    x = Harness(tmp_path, a, b, routes=[Route(name="guides", tags=["service"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    x.approve("guide", extra="tags: service\n")
    x.commit(["guide"])
    x.withdraw("guide")
    x.commit(["guide"])
    assert "guide" in b.tombstones and "guide" in a.tombstones
    puts = len(b.calls("PUT")) + len(a.calls("PUT"))
    x.router.routes = [Route(name="general", primary="p0")]   # p1 is no longer routed
    x.tick()
    x.tick()
    assert "guide" not in b.docs and "guide" not in a.docs and "guide" in b.tombstones   # the tombstone stays: nothing was put back
    assert len(b.calls("PUT")) + len(a.calls("PUT")) == puts
    close(x, a, b)


def seeded(tmp_path, n, tagged=True):
    """n documents tagged service, held by p1 (the guides route) and p0 (the default)."""
    a, b = fakes(2)
    x = Harness(tmp_path, a, b, routes=[Route(name="guides", tags=["service"], primary="p1", fallback=["p0"]), Route(name="general", primary="p0")])
    ids = [f"doc-{i}" for i in range(n)]
    for i in ids:
        x.approve(i, extra="tags: service\n")
    x.commit(ids)
    assert len(b.docs) == n
    return x, a, b, ids


def test_an_unroute_of_a_large_share_of_a_providers_documents_is_refused_loudly_and_deletes_nothing(tmp_path, caplog):
    x, a, b, ids = seeded(tmp_path, 10)
    for i in ids:
        x.approve(i)   # the route's tag is gone from every document: 10 of 10 would be unrouted from p1
    with caplog.at_level("ERROR", logger="synapse.knowledge.sync"):
        x.tick()
    assert len(b.docs) == 10 and b.calls("DELETE") == []
    assert "mass_unroute" in caplog.text and "provider=p1" in caplog.text and "KNOWLEDGE_SYNC_ALLOW_MASS_UNROUTE" in caplog.text
    close(x, a, b)


def test_the_allow_variable_lets_the_mass_unroute_through(tmp_path, monkeypatch):
    x, a, b, ids = seeded(tmp_path, 10)
    for i in ids:
        x.approve(i)
    monkeypatch.setenv("KNOWLEDGE_SYNC_ALLOW_MASS_UNROUTE", "1")
    x.tick()
    assert b.docs == {} and len(a.docs) == 10
    close(x, a, b)


def test_a_small_unroute_still_goes_through_below_the_minimum_and_below_the_fraction(tmp_path):
    x, a, b, ids = seeded(tmp_path, 4)
    for i in ids:
        x.approve(i)   # 4 of 4, under the minimum of 5
    x.tick()
    assert b.docs == {}
    close(x, a, b)
    (tmp_path / "big").mkdir()
    x, a, b, ids = seeded(tmp_path / "big", 24)
    for i in ids[:5]:
        x.approve(i)   # 5 of 24 is under a quarter
    x.tick()
    assert set(b.docs) == set(ids[5:])
    close(x, a, b)


def test_a_refused_pass_still_sends_withdrawals(tmp_path):
    x, a, b, ids = seeded(tmp_path, 10)
    for i in ids:
        x.approve(i)
    x.withdraw("doc-0")
    x.commit(["doc-0"])
    x.tick()
    assert "doc-0" in b.tombstones and len(b.docs) == 9   # the nine unroutes wait; the withdrawal went
    close(x, a, b)


def test_a_read_only_fallback_does_not_make_the_document_read_only(tmp_path):
    a, b = IngestFake(), IngestFake(caps={"supports": {"ingest": False}})
    x = Harness(tmp_path, a, b, routes=[Route(name="cards", tags=["cards"], primary="p0", fallback=["p1"]), Route(name="general", primary="p0")])
    x.approve("card-fees", extra="tags: cards\n")
    x.commit(["card-fees"])
    st = x.engine.status()["card-fees"]
    assert [(p.provider, p.state) for p in st.providers] == [("p0", "synced"), ("p1", "read_only")] and st.state == "synced"
    close(x, a, b)
