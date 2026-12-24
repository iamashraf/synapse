"""Contract v0.4 on the read path: a shed 503, past-period asks (as_of, include_superseded) and the superseded editions a default ask never gets.
Content is a runbook with two editions, so no provider type or domain is assumed."""
import asyncio
import time
from datetime import date

import pytest

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import CAPS, FakeProvider, Reply, body, ev

ASK = gr.Ask("how do I restart the worker", "unverified", None, "shared", RetrievalSettings())
V1 = ev("fake:runbook-v1", "Restart the worker.", document_id="runbook-v1", effective_date="2026-01-01", superseded_by="runbook-v2", valid_until="2026-06-01")
V2 = ev("fake:runbook-v2", "Drain, then restart the worker.", document_id="runbook-v2", effective_date="2026-06-01")


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def supports(fake, **flags):
    fake.caps = Reply(payload=CAPS | {"supports": flags})


def provider(fake, clock=time.monotonic, **kw) -> gr.RemoteProvider:
    return gr.RemoteProvider("ground", GroundClient(fake.url, "secret-token"), clock, judges=True, **kw)


def run(coro):
    return asyncio.run(coro)


def shed(retry_after=None, code="overloaded") -> Reply:
    return Reply(503, {"error": code}, headers={"Retry-After": retry_after} if retry_after else {})


def test_a_shed_503_skips_the_provider_until_retry_after_and_never_counts_as_a_failure(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = shed("7")
    for _ in range(5):
        with pytest.raises(Unavailable, match="overloaded"):
            run(p.search(ASK, 1.0))
        now[0] += 1.0
    assert len(fake.calls) == 1 and p.breaker.failures == 0   # skipped without a call, and never a failure
    now[0] += 5.0
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and len(fake.calls) == 2


def test_a_shed_503_without_a_usable_retry_after_still_backs_off_a_little_and_is_never_a_failure(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    for header in (None, "Wed, 21 Oct 2026 07:28:00 GMT", "abc"):
        fake.reply = shed(header)
        with pytest.raises(Unavailable, match="overloaded"):
            run(p.search(ASK, 1.0))
        with pytest.raises(Unavailable, match="overloaded"):   # inside the floor: skipped without a call
            run(p.search(ASK, 1.0))
        now[0] += 2.0
    assert len(fake.calls) == 3 and p.breaker.failures == 0


def test_a_retry_after_is_capped_at_300_seconds(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = shed("99999")
    with pytest.raises(Unavailable, match="overloaded"):
        run(p.search(ASK, 1.0))
    assert p.shed_until == pytest.approx(400.0, abs=1.0)


@pytest.mark.parametrize("reply", [Reply(503), shed(code="unavailable"), Reply(503, raw=b"not json"), Reply(503, [1, 2])])
def test_any_other_503_is_still_a_breaker_failure(fake, reply):
    p = provider(fake)
    fake.reply = reply
    with pytest.raises(Unavailable, match="http_503"):
        run(p.search(ASK, 1.0))
    assert p.breaker.failures == 1


def test_a_shed_reply_to_the_half_open_probe_neither_closes_nor_re_opens_the_breaker(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0], breaker_threshold=1, breaker_cooldown_s=10.0)
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        run(p.search(ASK, 1.0))
    now[0] += 11.0
    assert p.breaker.state() == "half_open"
    fake.reply = shed()
    with pytest.raises(Unavailable, match="overloaded"):
        run(p.search(ASK, 1.0))
    assert p.breaker.state() == "half_open" and p.breaker.failures == 1   # the probe slot is free again: the next call is the probe
    now[0] += 2.0   # past the short rest a shed reply with no Retry-After gets
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and p.breaker.state() == "closed"


def test_the_router_falls_through_to_the_fallback_on_a_shed_reply(fake):
    other = FakeProvider()
    try:
        a, b = provider(fake), gr.RemoteProvider("other", GroundClient(other.url, "secret-token"), judges=True)
        fake.reply = shed("5")
        r = gr.GroundRouter({"ground": a, "other": b}, [Route(primary="ground", fallback=["other"])])
        served = run(r.search(ASK, 3.0))
        assert served.by == "other" and served.primary_error == "overloaded" and a.breaker.failures == 0
    finally:
        other.close()


def busy(retry_after="2") -> Reply:
    return Reply(429, {"error": "busy"}, headers={"Retry-After": retry_after})


def test_a_busy_429_skips_the_provider_until_retry_after_and_never_trips_or_counts_a_failure(fake):
    now = [100.0]
    p = provider(fake, lambda: now[0])
    fake.reply = busy()
    for i in range(5):
        with pytest.raises(Unavailable, match="busy"):   # inside Retry-After the skip keeps the busy reason (logs key on it)
            run(p.search(ASK, 1.0))
        assert p.breaker.failures == 0 and p.breaker.state() == "closed"
        now[0] += 0.1
    assert len(fake.calls) == 1   # skipped without a call inside Retry-After
    now[0] += 3.0
    fake.reply = Reply()
    assert run(p.search(ASK, 1.0))[0].status == "ok" and len(fake.calls) == 2


@pytest.mark.parametrize("reply", [Reply(429, {"error": "rate_limited"}, headers={"Retry-After": "7"}), Reply(429, {"detail": "x"}, headers={"Retry-After": "7"}),
                                   Reply(429, headers={"Retry-After": "7"}, raw=b"busy")])
def test_any_other_429_still_trips_on_its_retry_after(fake, reply):
    p = provider(fake)
    fake.reply = reply
    with pytest.raises(Unavailable, match="http_429"):
        run(p.search(ASK, 1.0))
    with pytest.raises(Unavailable, match="breaker_open"):
        run(p.search(ASK, 1.0))


def test_the_router_falls_through_to_the_fallback_on_a_busy_429_without_opening_the_breaker(fake):
    other = FakeProvider()
    try:
        a, b = provider(fake), gr.RemoteProvider("other", GroundClient(other.url, "secret-token"), judges=True)
        fake.reply = busy()
        r = gr.GroundRouter({"ground": a, "other": b}, [Route(primary="ground", fallback=["other"])])
        served = run(r.search(ASK, 3.0))
        assert served.by == "other" and served.primary_error == "busy" and a.breaker.failures == 0 and a.breaker.state() == "closed"
    finally:
        other.close()


def _watch(p):
    """Counts the /ground requests the client has in flight at once; records the deadline each was given."""
    seen = {"now": 0, "peak": 0, "deadlines": []}
    inner = p.client.ground

    async def ground(*a, **kw):
        seen["now"] += 1
        seen["peak"] = max(seen["peak"], seen["now"])
        seen["deadlines"].append(a[3])
        try:
            return await inner(*a, **kw)
        finally:
            seen["now"] -= 1
    p.client.ground = ground
    return seen


@pytest.mark.parametrize("limits, peak", [({}, 1), ({"max_concurrency": 1}, 1), ({"max_concurrency": 0}, 1), ({"max_concurrency": True}, 1), ({"max_concurrency": 2}, 2)])
def test_requests_in_flight_never_exceed_max_concurrency(fake, limits, peak):
    fake.caps = Reply(payload=CAPS | {"limits": CAPS["limits"] | limits})
    fake.reply = Reply(delay=0.15)
    p = provider(fake)
    run(p.refresh_caps())   # capabilities first: a search that finds them still loading is caps_unknown
    seen = _watch(p)

    async def both():
        return await asyncio.gather(p.search(ASK, 3.0), p.search(ASK, 3.0), p.search(ASK, 3.0))
    assert all(r[0].status == "ok" for r in run(both())) and seen["peak"] == peak


def test_the_slots_are_one_until_the_capabilities_load_and_then_follow_the_limit(fake):
    fake.caps = Reply(payload=CAPS | {"limits": CAPS["limits"] | {"max_concurrency": 3}})
    p = provider(fake)

    async def sizes():
        before = p._semaphore()
        await p.refresh_caps()
        return before, p._semaphore(), p._semaphore()
    before, after, again = run(sizes())
    assert before._value == 1 and after._value == 3 and after is again and before is not after


def test_the_wait_for_a_slot_counts_against_the_deadline(fake):
    fake.reply = Reply(delay=0.4)
    p = provider(fake)
    run(p.refresh_caps())
    seen = _watch(p)

    async def both():
        return await asyncio.gather(p.search(ASK, 3.0), p.search(ASK, 3.0))
    run(both())
    assert seen["deadlines"][0] > 2.9 and seen["deadlines"][1] < 2.7   # the second waited for the first


def test_a_request_that_waits_out_its_deadline_for_a_slot_is_no_time_and_not_a_failure(fake):
    fake.reply = Reply(delay=0.6)
    p = provider(fake)
    run(p.refresh_caps())

    async def both():
        return await asyncio.gather(p.search(ASK, 3.0), p.search(ASK, 0.3), return_exceptions=True)
    first, second = run(both())
    assert first[0].status == "ok" and isinstance(second, Unavailable) and second.reason == "no_time"
    assert p.breaker.failures == 0 and len(fake.calls) == 1


def test_a_date_goes_to_a_provider_that_only_dates_and_never_with_include_superseded(fake):
    supports(fake, as_of=True)
    fake.reply = Reply(payload=body(evidence=[V2]))
    run(provider(fake).search(_past(as_of=date(2026, 7, 1)), 1.0))
    sent = fake.calls[0][1]
    assert sent["as_of"] == "2026-07-01" and "include_superseded" not in sent and None not in sent.values()


def test_a_provider_that_keeps_history_is_asked_for_it_and_never_for_a_date(fake):
    supports(fake, as_of=True, include_superseded=True)   # as_of would hide an unchanged document dated at upload (E21)
    fake.reply = Reply(payload=body(evidence=[V2]))
    run(provider(fake).search(_past(as_of=date(2026, 7, 1)), 1.0))
    sent = fake.calls[0][1]
    assert sent["include_superseded"] is True and "as_of" not in sent and None not in sent.values()


def test_a_document_with_no_edition_history_is_kept_for_a_past_date(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V2]))   # one edition, dated June: no lineage in the reply, so the date drops nothing
    got, _ = run(provider(fake).search(_past(as_of=date(2026, 3, 1)), 1.0))
    assert [p.doc_id for p, _ in got.passages] == ["runbook-v2"]


def _past(**kw) -> gr.Ask:
    return gr.Ask(ASK.query, ASK.tier, ASK.tag, ASK.scope, ASK.cfg, **kw)


def test_a_date_goes_as_a_range_to_a_provider_that_keeps_history_but_does_not_date_it(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1, V2]))
    got, _ = run(provider(fake).search(_past(as_of=date(2026, 3, 1)), 1.0))
    assert fake.calls[0][1]["include_superseded"] is True and "as_of" not in fake.calls[0][1]
    assert [p.doc_id for p, _ in got.passages] == ["runbook-v1"]   # in force on that day: v1 until 2026-06-01, v2 not yet


def test_the_end_of_an_old_edition_is_exclusive(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1, V2]))
    got, _ = run(provider(fake).search(_past(as_of=date(2026, 6, 1)), 1.0))
    assert [p.doc_id for p, _ in got.passages] == ["runbook-v2"]


def test_an_old_edition_with_no_end_date_is_never_in_force_on_a_date(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1 | {"valid_until": None}]))
    with pytest.raises(Unavailable, match="out_of_range"):
        run(provider(fake).search(_past(as_of=date(2026, 3, 1)), 1.0))


def test_a_provider_with_no_history_answers_a_date_from_what_it_has_and_sends_no_past_flag(fake):
    supports(fake)
    fake.reply = Reply(payload=body(evidence=[V2]))
    p = provider(fake)
    assert run(p.search(_past(as_of=date(2026, 7, 1)), 1.0))[0].status == "ok"
    assert fake.calls[0][1].keys().isdisjoint({"as_of", "include_superseded"})
    assert run(p.search(_past(as_of=date(2026, 3, 1)), 1.0))[0].status == "ok"   # no lineage in the reply: the router decides from the host table (E21)
    assert fake.calls[1][1].keys().isdisjoint({"as_of", "include_superseded"})


def test_an_old_edition_in_a_default_reply_is_refused_and_a_past_ask_may_have_it(fake):
    supports(fake, include_superseded=True)
    fake.reply = Reply(payload=body(evidence=[V1]))
    p = provider(fake)
    with pytest.raises(Unavailable, match="currency"):
        run(p.search(ASK, 1.0))
    assert run(p.search(_past(include_superseded=True), 1.0))[0].status == "ok"


def test_the_cache_key_separates_a_past_ask_from_a_default_one(fake):
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    p = r.providers["ground"]
    assert len({r._key(p, ASK), r._key(p, _past(include_superseded=True)), r._key(p, _past(as_of=date(2026, 3, 1)))}) == 3
    assert r._key(p, ASK) == r._key(p, _past(include_superseded=False))


def test_a_superseded_edition_is_served_to_a_past_ask_and_never_to_a_default_one(fake):
    supports(fake, include_superseded=True)
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    r.superseded = lambda: frozenset({"runbook-v1"})
    fake.reply = Reply(payload=body(evidence=[V1 | {"superseded_by": None}]))   # a provider that lost the link: the host's own table still holds
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(ASK, 3.0))
    assert run(r.search(_past(include_superseded=True), 3.0)).result.status == "ok"
    r.withdrawn = lambda: frozenset({"runbook-v1"})   # a withdrawn one is never served, past or not
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        run(r.search(_past(include_superseded=True), 3.0))


def test_a_superseded_drop_is_a_warning_and_a_withdrawn_drop_is_an_error(fake, caplog):
    import logging
    supports(fake, include_superseded=True)
    r = gr.GroundRouter({"ground": provider(fake)}, [Route(primary="ground")])
    r.superseded = lambda: frozenset({"runbook-v1"})
    fake.reply = Reply(payload=body(evidence=[V2, V1 | {"superseded_by": None}]))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge.ground"):
        run(r.search(ASK, 3.0))
    drops = [x for x in caplog.records if "dropped" in x.getMessage()]
    assert drops and all(x.levelno == logging.WARNING for x in drops)
    caplog.clear()
    r.withdrawn = lambda: frozenset({"runbook-v1"})
    with caplog.at_level(logging.INFO, logger="synapse.knowledge.ground"):
        run(r.search(ASK, 3.0))
    assert any(x.levelno == logging.ERROR and "withdrawn" in x.getMessage() for x in caplog.records)


@pytest.mark.parametrize("field,value", [("as_of", 1767225600), ("as_of", "2026-01-01T00:00:00"), ("as_of", "20260101"), ("include_superseded", "yes"), ("include_superseded", 1)])
def test_the_search_body_takes_only_a_utc_date_and_a_real_boolean(field, value):
    from pydantic import ValidationError

    from synapse.knowledge.app import SearchBody
    base = {"call_id": "c1", "query": "q", "tier": "unverified"}
    with pytest.raises(ValidationError):
        SearchBody.model_validate(base | {field: value})
    assert SearchBody.model_validate(base | {"as_of": "2026-01-01", "include_superseded": True}).as_of == date(2026, 1, 1)
