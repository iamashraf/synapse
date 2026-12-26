"""The provider layer: client and router against a fake provider server, every outcome and fault, with the real Synapse types."""
import asyncio
import hashlib
import json
import logging
import socket
import time

import pytest

from synapse.knowledge import result as gate
from synapse.knowledge.ground import mapping
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import MAX_BODY, GroundClient
from synapse.knowledge.ground.config import BREAKER_COOLDOWN_S, BREAKER_THRESHOLD, Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.passages import Passage
from synapse.knowledge.result import SearchResult
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, ev

LABELS = frozenset({"public"})
ASK = gr.Ask("what does a SWIFT payment cost", "unverified", None, "shared", RetrievalSettings())


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def provider(fake, clock=time.monotonic) -> gr.RemoteProvider:
    return gr.RemoteProvider("ground", GroundClient(fake.url, "secret-token"), clock, judges=True)


def run(coro):
    return asyncio.run(coro)


def raw(payload) -> bytes:
    return json.dumps(payload).encode()


def parse(raw, labels, top_k, allow_old, prefix="fake"):
    return mapping.parse(raw, labels, top_k, allow_old, prefix)


def reason_of(payload, labels=LABELS, top_k=3, allow_old=False, as_raw=None) -> str:
    with pytest.raises(Unavailable) as e:
        parse(as_raw if as_raw is not None else raw(payload), labels, top_k, allow_old)
    return e.value.reason


# ---- mapping: unit ----

def test_found_maps_evidence_to_a_real_passage():
    g = parse(raw(body(evidence=[ev(tags=["fees", "not-a-domain-tag"], title="")])), LABELS, 3, False)
    (p, s), = g.result.passages
    assert isinstance(p, Passage) and isinstance(g.result, SearchResult)
    assert (p.passage_id, p.doc_id, p.document, p.audience, p.effective_date, p.superseded_by, p.tags) == \
        ("fake:fees@2026-01-01", "fees", "fees", "public", "2026-01-01", None, ("fees",))
    assert p.heading_path == "Fees > Abroad" and g.result.status == "ok" and s == g.result.gate_score == 1.0
    assert g.index_version == "v1" and g.cacheable


def test_verified_label_makes_a_verified_passage():
    g = parse(raw(body(evidence=[ev(labels=("public", "verified"))])), frozenset({"public", "verified"}), 3, False)
    assert g.result.passages[0][0].audience == "verified"


def test_low_confidence_and_degraded_sit_at_the_gate():
    for flag in ("low_confidence", "degraded"):
        g = parse(raw(body(**{flag: True})), LABELS, 3, False)
        assert g.result.gate_score == gate.effective_threshold()
    assert not parse(raw(body(degraded=True)), LABELS, 3, False).cacheable


def test_more_evidence_than_top_k_is_cut_not_refused():
    many = [ev(id=f"fake:d{i}") for i in range(5)]
    assert len(parse(raw(body(evidence=many)), LABELS, 2, False).result.passages) == 2


def test_unknown_fields_are_ignored_and_unknown_reasons_are_none():
    g = parse(raw(body("none", reason="brand_new_reason", future={"x": 1})), LABELS, 3, False)
    assert g.result.status == "not_in_context" and g.result.passages == [] and g.cacheable
    assert parse(raw(body(evidence=[ev(future=1)], future=2)), LABELS, 3, False).result.status == "ok"


@pytest.mark.parametrize("reason", ["deadline", "step_limit"])
def test_none_for_deadline_or_step_limit_is_unavailable(reason):
    assert reason_of(body("none", reason=reason)) == reason


@pytest.mark.parametrize("name,payload,why", [
    ("wrong label", body(evidence=[ev(labels=("staff",))]), "labels"),
    ("one wrong of two", body(evidence=[ev(), ev(id="x", labels=("public", "verified"))]), "labels"),
    ("no labels", body(evidence=[ev(labels=())]), "labels"),
    ("sha mismatch", body(evidence=[ev(sha256="0" * 64)]), "sha256"),
    ("empty found", body("found", evidence=[]), "empty"),
    ("none with evidence", body("none", evidence=[ev()], reason="not_in_corpus"), "schema"),
    ("unknown status", body("clarify"), "schema"),
    ("no index_version", {k: v for k, v in body().items() if k != "index_version"}, "schema"),
    ("evidence not a list", body(evidence="x"), "schema"),
    ("no date", body(evidence=[ev(effective_date=None)]), "date"),
    ("bad date", body(evidence=[ev(effective_date="soon")]), "date"),
    ("superseded", body(evidence=[ev(superseded_by="fees-2")]), "currency"),
    ("missing text", body(evidence=[{k: v for k, v in ev().items() if k != "text"}]), "schema"),
    ("degraded not bool", body(degraded="yes"), "schema"),
    ("tags not a list", body(evidence=[ev(tags="fees")]), "schema")])
def test_a_body_that_breaks_the_contract_is_unavailable(name, payload, why):
    assert reason_of(payload) == why


def test_not_json_and_not_an_object_are_unavailable():
    assert reason_of(None, as_raw=b"{nope") == "json"
    assert reason_of(None, as_raw=b"[]") == "schema"
    assert reason_of(None, as_raw=b"[" * 100000) == "json"


def test_superseded_evidence_is_allowed_when_an_edition_was_asked_for():
    assert parse(raw(body(evidence=[ev(superseded_by="fees-2")])), LABELS, 3, True).result.status == "ok"


def test_the_sha_is_over_the_normalised_text_and_the_normalised_text_is_what_is_kept():
    loose = "a  b\xa0c\n d"   # NFKC turns the no-break space into a space; whitespace collapses
    tight = "a b c d"
    item = ev(text=loose, sha256=hashlib.sha256(tight.encode()).hexdigest())
    assert parse(raw(body(evidence=[item])), LABELS, 3, False).result.passages[0][0].text == tight
    assert reason_of(body(evidence=[ev(text=loose, sha256=hashlib.sha256(loose.encode()).hexdigest())])) == "sha256"


# ---- client: real HTTP ----

def test_request_carries_labels_by_tier_deadline_max_items_and_the_bearer(fake):
    p = provider(fake)
    run(p.search(ASK, 1.5))
    run(p.search(gr.Ask("another question", "verified", None, "shared", RetrievalSettings(top_k=5)), 1.5))
    (h1, b1), (h2, b2) = fake.calls
    assert b1["query"] == ASK.query and b1["labels"] == ["public"] and 900 < b1["deadline_ms"] <= 1000 and b1["max_items"] == 3   # 1.5 s, less the grace, less 0.5 s
    assert h1["Accept-Encoding"] == "identity"
    assert b2["labels"] == ["public", "verified"] and b2["max_items"] == 5
    assert h1["Authorization"] == "Bearer secret-token"


def test_tags_are_sent_only_when_the_provider_declares_them(fake):
    p = provider(fake)

    async def go():
        await p.search(gr.Ask("q two", "unverified", ("fees", "cards"), "shared", RetrievalSettings()), 1.5)
        await p.search(gr.Ask("q three", "unverified", "cards", "shared", RetrievalSettings()), 1.5)
    run(go())
    assert ["tags" in b for _, b in fake.calls] == [True, False] and fake.calls[0][1]["tags"] == ["fees"]


@pytest.mark.parametrize("caps", [{**CAPS, "provenance": "ungrounded"}, {**CAPS, "contract": "1.0"}])
def test_an_ungrounded_provider_or_another_contract_major_is_not_used(fake, caps):
    fake.caps = Reply(payload=caps)
    p = provider(fake)

    async def go():
        await p.refresh_caps()
        await p.search(ASK, 1.5)
    with pytest.raises(Unavailable, match="unsupported"):
        run(go())
    assert fake.calls == []


@pytest.mark.parametrize("reply,reason", [
    (Reply(500), "http_500"), (Reply(503), "http_503"), (Reply(429), "http_429"), (Reply(401), "config_http_401"),
    (Reply(422), "config_http_422"), (Reply(404), "config_http_404"), (Reply(408), "http_408"), (Reply(raw=b"nope"), "json"), (Reply(raw=b""), "json"),
    (Reply(payload=body(evidence=[ev(labels=("staff",))])), "labels"), (Reply(payload=body(evidence=[ev(sha256="0" * 64)])), "sha256"),
    (Reply(payload=body("found", evidence=[])), "empty"), (Reply(payload=body("none", reason="deadline")), "deadline"),
    (Reply(raw=b"x" * (MAX_BODY + 1)), "oversize")])
def test_each_fault_is_unavailable_with_its_code(fake, reply, reason):
    fake.reply = reply
    with pytest.raises(Unavailable) as e:
        run(provider(fake).search(ASK, 1.5))
    assert e.value.reason == reason


def test_a_slow_answer_ends_at_the_deadline(fake):
    fake.reply = Reply(delay=4.0)
    with pytest.raises(Unavailable, match="timeout"):   # the reply would have come at 4 s
        run(provider(fake).search(ASK, 0.2))


@pytest.mark.timing
def test_a_slow_answer_does_not_hold_the_caller_past_its_deadline(fake):
    fake.reply = Reply(delay=4.0)
    t = time.monotonic()
    with pytest.raises(Unavailable):
        run(provider(fake).search(ASK, 0.2))
    assert time.monotonic() - t < 1.0


def test_a_slow_drip_body_cannot_outlast_the_deadline(fake):
    fake.reply = Reply(drip=0.05)   # the body is a few hundred bytes: many seconds at one byte per 50 ms
    with pytest.raises(Unavailable, match="timeout"):
        run(provider(fake).search(ASK, 0.3))


@pytest.mark.timing
def test_a_slow_drip_body_does_not_hold_the_caller_past_its_deadline(fake):
    fake.reply = Reply(drip=0.05)
    t = time.monotonic()
    with pytest.raises(Unavailable):
        run(provider(fake).search(ASK, 0.3))
    assert time.monotonic() - t < 1.0


def dead_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def test_a_provider_that_is_down_is_unavailable_not_an_error():
    p = gr.RemoteProvider("ground", GroundClient(dead_url(), "t"), judges=True)   # construction touches nothing
    with pytest.raises(Unavailable, match="caps_unknown"):
        run(p.search(ASK, 1.0))


def test_429_with_retry_after_keeps_the_primary_skipped_until_it_passes(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(429, headers={"Retry-After": "7"})
    with pytest.raises(Unavailable, match="http_429"):
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    assert len(fake.calls) == 1
    now[0] += 7.5
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and len(fake.calls) == 2


def test_429_without_retry_after_falls_through_but_does_not_trip_alone(fake):
    p = provider(fake)
    fake.reply = Reply(429)
    for _ in range(2):
        with pytest.raises(Unavailable, match="http_429"):
            run(p.search(ASK, 1.0))
    assert len(fake.calls) == 2
    with pytest.raises(Unavailable, match="http_429"):
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):   # the third in a row opened it
        run(p.search(ASK, 1.0))


def test_retry_after_is_capped_and_a_date_is_no_hint(fake):
    p = provider(fake)
    fake.reply = Reply(429, headers={"Retry-After": "99999"})
    with pytest.raises(Unavailable) as e:
        run(p.search(ASK, 1.0))
    assert e.value.retry_after_s == 30.0
    p2 = provider(fake)
    fake.reply = Reply(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
    with pytest.raises(Unavailable) as e:
        run(p2.search(ASK, 1.0))
    assert e.value.retry_after_s == 0.0


def test_a_provider_deadline_decline_is_breaker_neutral(fake):
    p = provider(fake)
    fake.reply = Reply(payload=body("none", reason="deadline"))
    for _ in range(5):
        with pytest.raises(Unavailable, match="^deadline$"):
            run(p.search(ASK, 1.0))
    assert (p.breaker.failures, p.breaker.state(), p.shed_until) == (0, "closed", 0.0) and len(fake.calls) == 5   # every call went through


def test_a_client_timeout_counts_one_breaker_failure(fake):
    p = provider(fake)
    fake.reply = Reply(delay=5.0)
    with pytest.raises(Unavailable, match="^timeout$"):
        run(p.search(ASK, 0.3))
    assert (p.breaker.failures, p.breaker.state()) == (1, "closed")


def test_three_client_timeouts_open_the_breaker(fake):
    p = provider(fake)
    fake.reply = Reply(delay=5.0)
    for _ in range(3):
        with pytest.raises(Unavailable, match="^timeout$"):
            run(p.search(ASK, 0.3))
    assert p.breaker.state() == "open"
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 0.3))
    assert len(fake.calls) == 3


def test_the_body_deadline_is_half_a_second_under_the_wait_and_never_under_half_of_it(fake):
    p = provider(fake)
    run(p.search(ASK, 3.0))
    run(p.search(gr.Ask("another question", "unverified", None, "shared", RetrievalSettings()), 0.4))
    first, small = (c[1]["deadline_ms"] for c in fake.calls)   # less the little time the caps fetch took
    assert 2400 < first <= 2500 and 150 < small <= 200


def test_breaker_opens_after_three_failures_and_lets_one_probe_through(fake):
    now = [0.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(503)
    for _ in range(3):
        with pytest.raises(Unavailable, match="http_503"):
            run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    now[0] += BREAKER_COOLDOWN_S
    with pytest.raises(Unavailable, match="http_503"):   # the probe fails: open again, for a full cooldown
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))
    assert len(fake.calls) == 4
    now[0] += BREAKER_COOLDOWN_S
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok"
    assert run(p.search(ASK, 1.0))[0].status == "ok"   # closed again


def test_a_probe_the_worker_cancelled_does_not_wedge_the_breaker(fake):
    now = [0.0]
    p = provider(fake, lambda: now[0])
    fake.reply = Reply(503)
    for _ in range(3):
        with pytest.raises(Unavailable):
            run(p.search(ASK, 1.0))
    now[0] += BREAKER_COOLDOWN_S
    fake.reply = Reply(delay=3.0)

    async def go():
        probe = asyncio.create_task(p.search(ASK, 2.0))
        await asyncio.sleep(0.3)
        probe.cancel()   # the worker's timeout: nothing reports back
        with pytest.raises(asyncio.CancelledError):
            await probe
    run(go())
    assert p.breaker.blocked()   # one probe at a time
    now[0] += BREAKER_COOLDOWN_S
    assert not p.breaker.blocked()


def test_too_little_time_left_is_unavailable_without_a_call(fake):
    with pytest.raises(Unavailable, match="no_time"):
        run(provider(fake).search(ASK, 0.01))
    assert fake.calls == []


def test_the_token_and_the_query_never_reach_the_logs(fake, caplog):
    fake.reply = Reply(500)
    caplog.set_level(logging.DEBUG)
    r = router(fake)
    with pytest.raises(Unavailable):
        run(r.search(ASK, 1.0))
    assert "ground provider=ground unavailable" in caplog.text
    assert "secret-token" not in caplog.text and ASK.query not in caplog.text


# ---- router ----

def router(fake, second=None, clock=time.monotonic, **kw) -> gr.GroundRouter:
    """One default route: the fake provider "ground", then `second` (another fake) as its fallback."""
    providers = {"ground": provider(fake, clock)}
    if second:
        providers["second"] = gr.RemoteProvider("second", GroundClient(second.url, "t"), clock, judges=True)
    return gr.GroundRouter(providers, [Route(primary="ground", fallback=["second"] if second else [])], clock)


@pytest.fixture
def second():
    f = FakeProvider()
    yield f
    f.close()


def test_found_is_cached_under_provider_index_version_labels_and_query(fake):
    r = router(fake)

    async def go():
        a = await r.search(ASK, 2.0)
        b = await r.search(gr.Ask("  WHAT does a swift payment COST ", "unverified", None, "shared", RetrievalSettings()), 2.0)   # same question, normalised
        assert a.result is b.result and (a.by, b.by) == ("ground", "cache") and len(fake.calls) == 1
        await r.search(gr.Ask(ASK.query, "verified", None, "shared", RetrievalSettings()), 2.0)   # other labels: another key
        await r.search(gr.Ask(ASK.query, "unverified", "fees", "shared", RetrievalSettings()), 2.0)   # other tags: another key
        assert len(fake.calls) == 3
        fake.reply = Reply(payload=body(index_version="v2"))
        await r.search(gr.Ask("a different question", "unverified", None, "shared", RetrievalSettings()), 2.0)   # the index moved on
        await r.search(ASK, 2.0)
        assert len(fake.calls) == 5
    run(go())


def test_none_is_cached_and_final(fake, second):
    fake.reply = Reply(payload=body("none", reason="not_in_corpus"))
    r = router(fake, second)
    out = run(r.search(ASK, 2.0))
    assert out.result.status == "not_in_context" and out.by == "ground" and second.calls == []   # no fallthrough, no retry
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 1


def test_a_cache_entry_expires(fake):
    now = [0.0]
    r = router(fake, clock=lambda: now[0])
    run(r.search(ASK, 2.0))
    now[0] += gr.CACHE_TTL_S + 1
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 2


def test_the_cache_is_bounded(fake, monkeypatch):
    monkeypatch.setattr(gr, "CACHE_MAX", 2)
    r = router(fake)

    async def go():
        for q in ("one one", "two two", "three three"):
            await r.search(gr.Ask(q, "unverified", None, "shared", RetrievalSettings()), 2.0)
    run(go())
    assert len(r._cache) == 2


def test_unavailable_is_never_cached_and_degraded_is_not(fake):
    r = router(fake)
    fake.reply = Reply(500)
    for _ in range(2):
        with pytest.raises(Unavailable):
            run(r.search(ASK, 2.0))
    fake.reply = Reply(payload=body(degraded=True))
    run(r.search(ASK, 2.0))
    run(r.search(ASK, 2.0))
    assert len(fake.calls) == 4


def test_unavailable_falls_to_the_next_provider_of_the_route_and_that_answer_is_cached_under_its_name(fake, second):
    fake.reply = Reply(503)
    r = router(fake, second)
    out = run(r.search(ASK, 2.0))
    assert (out.by, out.primary_error) == ("second", "http_503") and out.result.passages[0][0].passage_id == "fake:fees@2026-01-01"
    assert len(second.calls) == 1 and second.calls[0][1]["query"] == ASK.query
    again = run(r.search(ASK, 2.0))   # the primary is asked first and fails again; the fallback's own cache entry answers
    assert (again.by, again.primary_error) == ("cache", "http_503") and len(second.calls) == 1 and len(fake.calls) == 2
    assert {k[0] for k in r._cache} == {"second"}


def test_without_a_fallback_unavailable_reaches_the_caller(fake):
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        run(router(fake).search(ASK, 2.0))


def test_every_provider_of_the_route_unavailable_raises_the_last_code(fake, second):
    fake.reply, second.reply = Reply(503), Reply(500)
    with pytest.raises(Unavailable, match="http_500"):
        run(router(fake, second).search(ASK, 2.0))


def test_a_provider_timeout_caps_its_deadline_and_the_next_one_gets_the_rest(fake, second):
    fake.reply = Reply(delay=5.0)
    r = router(fake, second)
    r.providers["ground"].timeout_s = 0.3
    out = run(r.search(ASK, 2.0))
    assert (out.by, out.primary_error) == ("second", "timeout")
    assert fake.calls[0][1]["deadline_ms"] <= 300
    assert 800 < second.calls[0][1]["deadline_ms"] < 1100   # 2.0 s, less about 0.4 s spent (0.3 s and the 0.1 s grace), less the grace, less 0.5 s


def test_a_timeout_larger_than_what_is_left_changes_nothing(fake):
    r = router(fake)
    r.providers["ground"].timeout_s = 60.0
    run(r.search(ASK, 1.0))
    assert 400 < fake.calls[0][1]["deadline_ms"] <= 450   # 0.9 s, less 0.5 s, but never under half


def test_no_time_left_asks_no_provider(fake, second):
    with pytest.raises(Unavailable, match="no_time"):
        run(router(fake, second).search(ASK, 0.1))
    assert fake.calls == [] and second.calls == []


def test_a_provider_down_at_start_leaves_the_service_degraded_not_stopped(second):
    down = gr.RemoteProvider("ground", GroundClient(dead_url(), "t"), judges=True)
    r = gr.GroundRouter({"ground": down, "second": gr.RemoteProvider("second", GroundClient(second.url, "t"), judges=True)},
                        [Route(primary="ground", fallback=["second"])])
    assert run(r.search(ASK, 2.0)).result.status == "ok"


def test_the_search_budget_is_inside_the_workers_timeout():
    from synapse.workers import knowledge_client
    assert gr.SEARCH_BUDGET_S <= knowledge_client.TIMEOUT - 0.2   # the reply's own hop and the trimming


# ---- routes ----

def ask_in(scope="shared", tag=None, query="what does a SWIFT payment cost"):
    return gr.Ask(query, "unverified", tag, scope, RetrievalSettings())


@pytest.fixture
def three():
    fakes = [FakeProvider() for _ in range(3)]
    yield fakes
    for f in fakes:
        f.close()


def routed(fakes, routes, clock=time.monotonic) -> gr.GroundRouter:
    providers = {n: gr.RemoteProvider(n, GroundClient(f.url, "t"), clock, judges=True) for n, f in zip("abc", fakes, strict=False)}
    return gr.GroundRouter(providers, routes, clock)


def test_the_first_matching_route_wins_and_an_unknown_scope_goes_to_the_default(three):
    r = routed(three, [Route(scope=["cards_help"], primary="a"), Route(tags=["cards"], primary="b"), Route(primary="c")])
    cases = (("cards_help", None, "a"), ("cards_help", "cards", "a"), ("loans_help", "cards", "b"), ("loans_help", ("fees", "cards"), "c"),   # all the tags must be in the route
             ("loans_help", "fees", "c"), ("nobody_knows", None, "c"))
    for i, (scope, tag, want) in enumerate(cases):
        assert run(r.search(ask_in(scope, tag, f"question {i}"), 2.0)).by == want


def test_a_route_with_scope_and_tags_needs_both(three):
    r = routed(three, [Route(scope=["cards_help"], tags=["cards"], primary="a"), Route(primary="c")])
    assert run(r.search(ask_in("cards_help", "fees", "q1"), 2.0)).by == "c"
    assert run(r.search(ask_in("loans_help", "cards", "q2"), 2.0)).by == "c"
    assert run(r.search(ask_in("cards_help", ("fees", "cards"), "q3"), 2.0)).by == "c"   # fees is not in the route's tags
    assert run(r.search(ask_in("cards_help", ("cards",), "q4"), 2.0)).by == "a"


def test_a_none_from_one_route_never_asks_a_provider_of_another_route(three):
    three[0].reply = Reply(payload=body("none", reason="not_in_corpus"))
    r = routed(three, [Route(scope=["cards_help"], primary="a"), Route(primary="c")])
    assert run(r.search(ask_in("cards_help"), 2.0)).result.status == "not_in_context"
    assert three[1].calls == [] and three[2].calls == []


def test_the_fallback_of_a_route_is_asked_only_when_the_primary_is_unavailable(three):
    r = routed(three, [Route(primary="a", fallback=["b", "c"])])
    three[0].reply = Reply(payload=body("none", reason="not_in_corpus"))
    run(r.search(ask_in(), 2.0))
    assert three[1].calls == []
    three[0].reply, three[1].reply = Reply(500), Reply(503)
    out = run(r.search(ask_in(query="another question"), 2.0))
    assert (out.by, out.primary_error) == ("c", "http_500") and len(three[1].calls) == 1


def test_two_routes_naming_one_provider_share_its_breaker_and_caps(three):
    three[0].reply = Reply(500)
    r = routed(three, [Route(scope=["cards_help"], primary="a"), Route(primary="a")])
    for i in range(BREAKER_THRESHOLD):
        with pytest.raises(Unavailable):
            run(r.search(ask_in("cards_help", query=f"question {i}"), 2.0))
    with pytest.raises(Unavailable, match="breaker_open"):   # the other route sees the same provider, already open
        run(r.search(ask_in("loans_help", query="another one"), 2.0))
    assert len(three[0].calls) == BREAKER_THRESHOLD and len(r.providers) == 3


def test_the_cache_is_per_serving_provider(three):
    r = routed(three, [Route(scope=["cards_help"], primary="a"), Route(primary="b")])
    assert [run(r.search(ask_in(s), 2.0)).by for s in ("cards_help", "loans_help", "cards_help", "loans_help")] == ["a", "b", "cache", "cache"]
    assert len(three[0].calls) == len(three[1].calls) == 1


def test_the_providers_own_limit_beats_the_file_default(fake):
    long = ask_in(query="q" * 50)
    small = gr.RemoteProvider("ground", GroundClient(fake.url, "t"), max_query_chars=10, judges=True)
    with pytest.raises(Unavailable, match="query_too_long"):   # capabilities declare no limit: the file's default
        fake.caps = Reply(payload={k: v for k, v in CAPS.items() if k != "limits"})
        run(small.search(long, 1.0))
    fake.caps = Reply(payload={**CAPS, "limits": {"max_query_chars": 500}})
    fresh = gr.RemoteProvider("ground", GroundClient(fake.url, "t"), max_query_chars=10, judges=True)
    assert run(fresh.search(long, 1.0))[0].status == "ok"   # the provider's 500 is the ceiling, not the 10
    fake.caps = Reply(payload={**CAPS, "limits": {"max_query_chars": 20}})
    with pytest.raises(Unavailable, match="query_too_long"):
        run(gr.RemoteProvider("ground", GroundClient(fake.url, "t"), max_query_chars=1000, judges=True).search(long, 1.0))


@pytest.mark.parametrize("caps,down", [(Reply(payload=CAPS), []), (Reply(500), ["ground"]),
                                       (Reply(payload={**CAPS, "provenance": "ungrounded"}), ["ground"])])
def test_the_probe_loads_capabilities_now_and_names_a_provider_that_may_not_be_used(fake, caps, down):
    fake.caps = caps
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    assert run(r.probe()) == down and fake.calls == []   # capabilities only: no search is sent


# ---- deadline_ms is clamped to the provider's advertised limit ----

def _deadline_sent(fake, limits, wait_s=5.0):
    fake.caps = Reply(payload={**CAPS, "limits": limits} if limits is not None else CAPS)
    run(provider(fake).search(ASK, wait_s))
    return fake.calls[-1][1]["deadline_ms"]


def test_deadline_ms_is_clamped_to_the_providers_max_deadline_ms(fake):
    assert _deadline_sent(fake, {"max_deadline_ms": 2300}) == 2300   # 5.0 s wait would send 4500


def test_a_deadline_under_the_limit_is_sent_as_it_was(fake):
    assert 900 < _deadline_sent(fake, {"max_deadline_ms": 2300}, wait_s=1.5) <= 1000


def test_no_declared_limit_or_a_junk_one_changes_nothing(fake):
    assert _deadline_sent(fake, None) > 4000
    for junk in ("2300", 0, -5, True, None, 1.5, [2300]):
        assert _deadline_sent(fake, {"max_deadline_ms": junk}) > 4000
